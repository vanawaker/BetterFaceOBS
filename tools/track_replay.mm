// Run the plugin's FaceTracker over a video file, outside OBS, at the video's own pace.
//
//   track_replay VIDEO DUMP [--fast] [--rotation 0|90|180|270] [--check-output] [--check-switches]
//
// Writes DUMP.1.csv (same format as BETTERFACE_DUMP in OBS) with raw and smoothed landmarks per
// face per frame, plus DUMP.frames.csv (frame number, video time). Built by tools/build_replay.sh.
// --fast waits for each background detection instead of pacing at real time (deterministic).

#include "../plugin/src/tracker.h"

#import <AVFoundation/AVFoundation.h>
#import <Accelerate/Accelerate.h>
#import <Foundation/Foundation.h>

#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <thread>
#include <sys/stat.h>

// Exercise one tracker, including direction changes that do not resize the source.
// Mirror the camera mounting by rotating a fixed frame opposite to the correction.
static bool check_switches(const vImage_Buffer &upright)
{
	FaceTracker tracker;
	SegMask mask;
	Landmarks baseline;
	uint64_t frame = 0;
	double now = 0;
	int last_id = -1;
	for (int angle : {0, 90, 270, 90, 180, 0}) {
		const bool sideways = angle == 90 || angle == 270;
		const int w = (int)(sideways ? upright.height : upright.width);
		const int h = (int)(sideways ? upright.width : upright.height);
		int stride = 0;
		if (!tracker.begin_frame(w, h, &stride, angle) || !tracker.faces().empty())
			return false;
		tracker.latest_seg(mask);
		if (mask.serial)
			return false;
		tracker.cancel_frame();
		if (tracker.end_frame(w, h, now, true))
			return false;
		for (int i = 0; i < 8; ++i) {
			auto *p = tracker.begin_frame(w, h, &stride, angle);
			vImage_Buffer dst{p, (size_t)h, (size_t)w, (size_t)stride};
			const Pixel_8888 black = {};
			const bool segment = i != 4;
			now += i == 7 ? 1.0 : 1.0 / 30.0;
			if (!p || vImageRotate90_ARGB8888(&upright, &dst, angle / 90, black, kvImageNoFlags) ||
			    !tracker.end_frame(w, h, now, segment))
				return false;
			++frame;
			if (i == 7) {
				// The first frame after a gap may have a fresh mask or none, never the previous one.
				tracker.latest_seg(mask);
				if (mask.serial && mask.serial != frame)
					return false;
			}
			// Leave one request in flight before disabling and before switching.
			if (i == 3 || i == 7)
				continue;
			tracker.wait_for_analysis();
			tracker.latest_seg(mask);
			if (i == 4 && mask.serial)
				return false;
			if (i != 6)
				continue;
			if (mask.serial != frame || tracker.faces().size() != 1)
				return false;
			const auto &face = tracker.faces()[0];
			if (face.id == last_id)
				return false;
			if (last_id < 0)
				baseline = face.lm;
			last_id = face.id;
			for (int k = 0; k < kNumPoints; k++) {
				Vec2 q = face.lm.p[k];
				switch (angle) {
				case 90: q = {h - q.y, q.x}; break;
				case 180: q = {w - q.x, h - q.y}; break;
				case 270: q = {q.y, w - q.x}; break;
				}
				if (!(length(q - baseline.p[k]) < 5.0f))
					return false;
			}
		}
	}
	printf("Switch, cancel and segmentation tests passed (%llu frames)\n", (unsigned long long)frame);
	return true;
}

static bool scale_frame(CVPixelBufferRef pb, vImage_Buffer &dst)
{
	if (!dst.data || CVPixelBufferLockBaseAddress(pb, kCVPixelBufferLock_ReadOnly) != kCVReturnSuccess)
		return false;
	const vImage_Buffer src{CVPixelBufferGetBaseAddress(pb), CVPixelBufferGetHeight(pb),
				CVPixelBufferGetWidth(pb), CVPixelBufferGetBytesPerRow(pb)};
	const bool ok = src.data && src.rowBytes >= src.width * 4 &&
			!vImageScale_ARGB8888(&src, &dst, nullptr, kvImageHighQualityResampling);
	CVPixelBufferUnlockBaseAddress(pb, kCVPixelBufferLock_ReadOnly);
	return ok;
}

static void vision_size(int src_w, int src_h, int *w, int *h)
{
	const int long_side = 1280; // same as frame-convert.cpp
	int l = std::max(src_w, src_h);
	if (l <= long_side) {
		*w = src_w;
		*h = src_h;
		return;
	}
	float s = (float)long_side / (float)l;
	*w = std::max(2, (int)std::lround(src_w * s));
	*h = std::max(2, (int)std::lround(src_h * s));
}

int main(int argc, char **argv)
{
	if (argc < 3) {
		fprintf(stderr, "usage: track_replay VIDEO DUMP [--fast] [--rotation 0|90|180|270] [--check-output] [--check-switches]\n");
		return 2;
	}
	bool fast = false, check = false, switches = false;
	int rotation = 0;
	for (int i = 3; i < argc; ++i) {
		std::string arg = argv[i];
		if (arg == "--fast")
			fast = true;
		else if (arg == "--check-output")
			check = true;
		else if (arg == "--check-switches")
			switches = true;
		else if (arg == "--rotation" && i + 1 < argc) {
			std::string value = argv[++i];
			if (value != "0" && value != "90" && value != "180" && value != "270")
				return 2;
			rotation = std::stoi(value);
		} else
			return 2;
	}
	if (switches && rotation)
		return 2;
	umask(0077);
	if (setenv("BETTERFACE_DUMP", argv[2], 1))
		return 1;
	std::string frames_path = std::string(argv[2]) + ".frames.csv";

	@autoreleasepool {
		NSURL *url = [NSURL fileURLWithPath:[NSString stringWithUTF8String:argv[1]]];
		AVURLAsset *asset = [AVURLAsset URLAssetWithURL:url options:nil];
		AVAssetTrack *track = [[asset tracksWithMediaType:AVMediaTypeVideo] firstObject];
		if (!track) {
			fprintf(stderr, "no video track\n");
			return 1;
		}
		NSError *err = nil;
		AVAssetReader *reader = [AVAssetReader assetReaderWithAsset:asset error:&err];
		AVAssetReaderTrackOutput *out = [AVAssetReaderTrackOutput
			assetReaderTrackOutputWithTrack:track
					 outputSettings:@{(id)kCVPixelBufferPixelFormatTypeKey: @(kCVPixelFormatType_32BGRA)}];
		[reader addOutput:out];
		[reader startReading];

		FaceTracker tracker;
		FILE *ff = fopen(frames_path.c_str(), "wx");
		FILE *points = check ? fopen((std::string(argv[2]) + ".source.csv").c_str(), "wx") : nullptr;
		if (!ff || (check && !points))
			return 1;
		SegMask mask;
		auto start = std::chrono::steady_clock::now();
		double t0 = -1;
		int n = 0;
		while (CMSampleBufferRef sb = [out copyNextSampleBuffer]) {
			double pts = CMTimeGetSeconds(CMSampleBufferGetPresentationTimeStamp(sb));
			if (t0 < 0)
				t0 = pts;
			CVPixelBufferRef pb = CMSampleBufferGetImageBuffer(sb);
			if (!pb) {
				CFRelease(sb);
				return 1;
			}
			int sw = (int)CVPixelBufferGetWidth(pb), sh = (int)CVPixelBufferGetHeight(pb);
			int vw, vh;
			vision_size(sw, sh, &vw, &vh);
			if (!fast) {
				auto due = start + std::chrono::duration<double>(pts - t0);
				std::this_thread::sleep_until(due);
			}
			int stride = 0;
			uint8_t *dst = tracker.begin_frame(vw, vh, &stride, rotation);
			vImage_Buffer d{dst, (size_t)vh, (size_t)vw, (size_t)stride};
			bool scaled = scale_frame(pb, d);
			CFRelease(sb);
			if (!scaled)
				return 1;
			if (switches && n == 15 && !check_switches(d)) {
				fprintf(stderr, "Live direction or segmentation check failed\n");
				return 1;
			}
			// Video time as the clock, so the One Euro filters see the real frame spacing
			if (!tracker.end_frame((float)sw, (float)sh, pts - t0, check))
				return 1;
			fprintf(ff, "%d,%.4f\n", ++n, pts - t0);
			if (fast || check)
				tracker.wait_for_analysis();
			if (check) {
				tracker.latest_seg(mask);
				if (mask.serial != (uint64_t)n) {
					fprintf(stderr, "Missing or stale segmentation on frame %d\n", n);
					return 1;
				}
				for (const auto &face : tracker.faces()) {
					fprintf(points, "%d,%d,%d,%d,%d", n, face.id, mask.w, mask.h, face.skin.valid);
					for (auto p : face.lm.p)
						fprintf(points, ",%.3f,%.3f", p.x, p.y);
					fprintf(points, "\n");
				}
			}
		}
		if (fclose(ff) || reader.status != AVAssetReaderStatusCompleted || n == 0 || (switches && n < 16))
			return 1;
		if (points) {
			if (fclose(points) || !mask.serial || mask.data.empty())
				return 1;
			FILE *pgm = fopen((std::string(argv[2]) + ".mask.pgm").c_str(), "wbx");
			if (!pgm)
				return 1;
			fprintf(pgm, "P5\n%d %d\n255\n", mask.w, mask.h);
			const size_t written = fwrite(mask.data.data(), 1, mask.data.size(), pgm);
			if (fclose(pgm) != 0 || written != mask.data.size())
				return 1;
		}
		printf("%d frames\n", n);
	}
	return 0;
}

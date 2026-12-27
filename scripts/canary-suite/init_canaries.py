#!/usr/bin/env python3
"""
Create the 4 generic native Xcode (.xcodeproj) Canary projects under samples/canaries/:
  1. Canary1_iOSMetalApp      : Multi-target iOS App (StaticLib dependency + UIKit/Metal animated GPU + HUD)
  2. Canary2_MacUniversalApp  : Universal (arm64 + x86_64) macOS Cocoa + Metal GPU GUI App + Hardened Runtime + DMG
  3. Canary3_XCFrameworkApp   : Multi-slice .xcframework + embedded @rpath .dylib + Entitlements (macOS & iOS)
  4. Canary4_Xcode16Modern    : Xcode 16 PBXFileSystemSynchronizedRootGroup + exception set + 2-level .xcconfig inheritance
"""

from __future__ import annotations

import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CANARIES_DIR = ROOT / "samples" / "canaries"


def write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content.lstrip("\n"), encoding="utf-8")


# ============================================================================
# Canary 1: Multi-target iOS App (StaticLib + UIKit + Metal GPU + HUD)
# ============================================================================

def create_canary1_ios() -> Path:
    base = CANARIES_DIR / "Canary1_iOSMetalApp"
    write_text(base / "Core" / "canary_core.hpp", """
#pragma once
#include <cstdint>
#include <string>

namespace canary {
uint64_t atomic_sum(int count);
std::string exception_check(int x);
const char* arch_label();
}
""")
    write_text(base / "Core" / "canary_core.cpp", """
#include "canary_core.hpp"
#include <atomic>
#include <stdexcept>
#include <thread>
#include <vector>

namespace canary {
uint64_t atomic_sum(int count) {
    std::atomic<uint64_t> acc{0};
    auto worker = [&](int start, int end) {
        for (int i = start; i <= end; ++i) {
            acc.fetch_add(static_cast<uint64_t>(i), std::memory_order_relaxed);
        }
    };
    int mid = count / 2;
    std::thread t1(worker, 1, mid);
    std::thread t2(worker, mid + 1, count);
    t1.join();
    t2.join();
    return acc.load();
}

std::string exception_check(int x) {
    try {
        if (x < 0) throw std::runtime_error("canary_exc_ok");
        return "no_throw";
    } catch (const std::exception& e) {
        return std::string("caught:") + e.what();
    }
}

const char* arch_label() {
#if defined(__aarch64__)
    return "arm64";
#elif defined(__x86_64__)
    return "x86_64";
#else
    return "unknown";
#endif
}
}
""")
    write_text(base / "App" / "main.mm", r"""
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <QuartzCore/CAMetalLayer.h>
#import <UIKit/UIKit.h>

#include "canary_core.hpp"
#include <cmath>
#include <cstdint>
#include <string>

@interface CanaryMetalView : UIView
@end

@implementation CanaryMetalView
+ (Class)layerClass { return [CAMetalLayer class]; }
@end

@interface Canary1AppDelegate : UIResponder <UIApplicationDelegate>
@property (strong, nonatomic) UIWindow *window;
@property (strong, nonatomic) id<MTLDevice> device;
@property (strong, nonatomic) id<MTLCommandQueue> queue;
@property (strong, nonatomic) CAMetalLayer *metalLayer;
@property (strong, nonatomic) CADisplayLink *displayLink;
@property (strong, nonatomic) UILabel *fpsLabel;
@property (assign, nonatomic) double phase;
@property (assign, nonatomic) uint64_t frameCount;
@end

@implementation Canary1AppDelegate

- (BOOL)application:(UIApplication *)application didFinishLaunchingWithOptions:(NSDictionary *)launchOptions {
    (void)application;
    (void)launchOptions;

    bool avail15 = false;
    bool avail18 = false;
    if (@available(iOS 15.0, *)) avail15 = true;
    if (@available(iOS 18.0, *)) avail18 = true;

    uint64_t asum = canary::atomic_sum(200);
    std::string exc = canary::exception_check(-5);

    self.device = MTLCreateSystemDefaultDevice();
    self.queue = [self.device newCommandQueue];
    NSString *gpuName = self.device ? [self.device name] : @"NoMetalDevice";

    NSLog(@"[Canary1-iOS] PASS arch=%s ios15=%d ios18=%d atomic=%llu exc=%s gpu=%@",
          canary::arch_label(), avail15 ? 1 : 0, avail18 ? 1 : 0,
          static_cast<unsigned long long>(asum), exc.c_str(), gpuName);

    CGRect bounds = [[UIScreen mainScreen] bounds];
    self.window = [[UIWindow alloc] initWithFrame:bounds];

    UIViewController *vc = [[UIViewController alloc] init];
    CanaryMetalView *view = [[CanaryMetalView alloc] initWithFrame:bounds];
    view.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    vc.view = view;

    // Visible HUD Card proving native .xcodeproj -> Windows -> iOS IPA works
    UIView *card = [[UIView alloc] initWithFrame:CGRectMake(24, 90, bounds.size.width - 48, 250)];
    card.backgroundColor = [[UIColor colorWithRed:0.06 green:0.09 blue:0.16 alpha:0.86] colorWithAlphaComponent:0.88];
    card.layer.cornerRadius = 18.0;
    card.layer.borderWidth = 2.0;
    card.layer.borderColor = [UIColor colorWithRed:0.30 green:0.78 blue:1.0 alpha:0.9].CGColor;
    card.autoresizingMask = UIViewAutoresizingFlexibleWidth;

    UILabel *title = [[UILabel alloc] initWithFrame:CGRectMake(18, 16, card.bounds.size.width - 36, 34)];
    title.text = @"XCodeCross Canary 1 (iOS)";
    title.textColor = [UIColor colorWithRed:0.40 green:0.88 blue:1.0 alpha:1.0];
    title.font = [UIFont boldSystemFontOfSize:22];
    [card addSubview:title];

    UILabel *info = [[UILabel alloc] initWithFrame:CGRectMake(18, 56, card.bounds.size.width - 36, 130)];
    info.numberOfLines = 0;
    info.textColor = [UIColor whiteColor];
    info.font = [UIFont monospacedSystemFontOfSize:13 weight:UIFontWeightMedium];
    info.text = [NSString stringWithFormat:
        @"Frontend : Generic .xcodeproj AST\n"
        @"Arch     : %s  (iOS15=%d iOS18=%d)\n"
        @"StaticLib: atomic=%llu  %s\n"
        @"GPU      : %@",
        canary::arch_label(), avail15 ? 1 : 0, avail18 ? 1 : 0,
        static_cast<unsigned long long>(asum), exc.c_str(), gpuName];
    [card addSubview:info];

    self.fpsLabel = [[UILabel alloc] initWithFrame:CGRectMake(18, 196, card.bounds.size.width - 36, 36)];
    self.fpsLabel.textColor = [UIColor colorWithRed:0.45 green:1.0 blue:0.65 alpha:1.0];
    self.fpsLabel.font = [UIFont monospacedSystemFontOfSize:15 weight:UIFontWeightBold];
    self.fpsLabel.text = @"Metal Frames: 0";
    [card addSubview:self.fpsLabel];

    [view addSubview:card];

    self.window.rootViewController = vc;
    [self.window makeKeyAndVisible];

    self.metalLayer = (CAMetalLayer *)view.layer;
    self.metalLayer.device = self.device;
    self.metalLayer.pixelFormat = MTLPixelFormatBGRA8Unorm;
    self.metalLayer.framebufferOnly = YES;
    self.metalLayer.contentsScale = [UIScreen mainScreen].scale;

    self.displayLink = [CADisplayLink displayLinkWithTarget:self selector:@selector(renderFrame:)];
    [self.displayLink addToRunLoop:[NSRunLoop mainRunLoop] forMode:NSDefaultRunLoopMode];
    return YES;
}

- (void)renderFrame:(CADisplayLink *)link {
    (void)link;
    @autoreleasepool {
        id<CAMetalDrawable> drawable = [self.metalLayer nextDrawable];
        if (!drawable) return;
        self.phase += 0.04;
        self.frameCount += 1;
        double r = 0.25 + 0.20 * std::sin(self.phase);
        double g = 0.35 + 0.25 * std::sin(self.phase + 2.094);
        double b = 0.55 + 0.30 * std::sin(self.phase + 4.188);

        MTLRenderPassDescriptor *pass = [MTLRenderPassDescriptor renderPassDescriptor];
        pass.colorAttachments[0].texture = drawable.texture;
        pass.colorAttachments[0].loadAction = MTLLoadActionClear;
        pass.colorAttachments[0].storeAction = MTLStoreActionStore;
        pass.colorAttachments[0].clearColor = MTLClearColorMake(r, g, b, 1.0);

        id<MTLCommandBuffer> cmd = [self.queue commandBuffer];
        id<MTLRenderCommandEncoder> enc = [cmd renderCommandEncoderWithDescriptor:pass];
        [enc endEncoding];
        [cmd presentDrawable:drawable];
        [cmd commit];

        if (self.frameCount % 10 == 0) {
            self.fpsLabel.text = [NSString stringWithFormat:@"Metal Live Frames: %llu [OK]",
                                  static_cast<unsigned long long>(self.frameCount)];
        }
    }
}
@end

int main(int argc, char *argv[]) {
    @autoreleasepool {
        return UIApplicationMain(argc, argv, nil, NSStringFromClass([Canary1AppDelegate class]));
    }
}
""")
    write_text(base / "Canary1_iOSMetalApp.xcodeproj" / "project.pbxproj", """
// !$*UTF8*$!
{
	archiveVersion = 1;
	classes = {};
	objectVersion = 56;
	objects = {
/* Begin PBXBuildFile section */
		110000000000000000000001 /* canary_core.cpp in Sources */ = {isa = PBXBuildFile; fileRef = 210000000000000000000001; };
		110000000000000000000002 /* main.mm in Sources */ = {isa = PBXBuildFile; fileRef = 210000000000000000000002; };
		110000000000000000000003 /* libCanaryCore.a in Frameworks */ = {isa = PBXBuildFile; fileRef = 210000000000000000000010; };
		110000000000000000000004 /* Foundation.framework in Frameworks */ = {isa = PBXBuildFile; fileRef = 210000000000000000000020; };
		110000000000000000000005 /* UIKit.framework in Frameworks */ = {isa = PBXBuildFile; fileRef = 210000000000000000000021; };
		110000000000000000000006 /* Metal.framework in Frameworks */ = {isa = PBXBuildFile; fileRef = 210000000000000000000022; };
		110000000000000000000007 /* QuartzCore.framework in Frameworks */ = {isa = PBXBuildFile; fileRef = 210000000000000000000023; };
/* End PBXBuildFile section */

/* Begin PBXFileReference section */
		210000000000000000000001 /* canary_core.cpp */ = {isa = PBXFileReference; path = canary_core.cpp; sourceTree = "<group>"; };
		210000000000000000000002 /* main.mm */ = {isa = PBXFileReference; path = main.mm; sourceTree = "<group>"; };
		210000000000000000000010 /* libCanaryCore.a */ = {isa = PBXFileReference; explicitFileType = archive.ar; path = libCanaryCore.a; sourceTree = BUILT_PRODUCTS_DIR; };
		210000000000000000000011 /* Canary1_iOSMetalApp.app */ = {isa = PBXFileReference; explicitFileType = wrapper.application; path = Canary1_iOSMetalApp.app; sourceTree = BUILT_PRODUCTS_DIR; };
		210000000000000000000020 /* Foundation.framework */ = {isa = PBXFileReference; path = System/Library/Frameworks/Foundation.framework; sourceTree = SDKROOT; };
		210000000000000000000021 /* UIKit.framework */ = {isa = PBXFileReference; path = System/Library/Frameworks/UIKit.framework; sourceTree = SDKROOT; };
		210000000000000000000022 /* Metal.framework */ = {isa = PBXFileReference; path = System/Library/Frameworks/Metal.framework; sourceTree = SDKROOT; };
		210000000000000000000023 /* QuartzCore.framework */ = {isa = PBXFileReference; path = System/Library/Frameworks/QuartzCore.framework; sourceTree = SDKROOT; };
/* End PBXFileReference section */

/* Begin PBXGroup section */
		310000000000000000000001 = {
			isa = PBXGroup;
			children = (
				310000000000000000000002 /* Core */,
				310000000000000000000003 /* App */,
			);
			sourceTree = "<group>";
		};
		310000000000000000000002 /* Core */ = {
			isa = PBXGroup;
			children = (210000000000000000000001,);
			path = Core;
			sourceTree = "<group>";
		};
		310000000000000000000003 /* App */ = {
			isa = PBXGroup;
			children = (210000000000000000000002,);
			path = App;
			sourceTree = "<group>";
		};
/* End PBXGroup section */

/* Begin PBXFrameworksBuildPhase section */
		410000000000000000000001 /* Frameworks */ = {
			isa = PBXFrameworksBuildPhase;
			files = (
				110000000000000000000003,
				110000000000000000000004,
				110000000000000000000005,
				110000000000000000000006,
				110000000000000000000007,
			);
		};
/* End PBXFrameworksBuildPhase section */

/* Begin PBXSourcesBuildPhase section */
		420000000000000000000001 /* Sources */ = {
			isa = PBXSourcesBuildPhase;
			files = (110000000000000000000001,);
		};
		420000000000000000000002 /* Sources */ = {
			isa = PBXSourcesBuildPhase;
			files = (110000000000000000000002,);
		};
/* End PBXSourcesBuildPhase section */

/* Begin PBXTargetDependency section */
		510000000000000000000001 /* PBXTargetDependency */ = {
			isa = PBXTargetDependency;
			target = 610000000000000000000001;
		};
/* End PBXTargetDependency section */

/* Begin PBXNativeTarget section */
		610000000000000000000001 /* CanaryCore */ = {
			isa = PBXNativeTarget;
			buildConfigurationList = 710000000000000000000002;
			buildPhases = (420000000000000000000001,);
			dependencies = ();
			name = CanaryCore;
			productName = CanaryCore;
			productReference = 210000000000000000000010;
			productType = "com.apple.product-type.library.static";
		};
		610000000000000000000002 /* Canary1_iOSMetalApp */ = {
			isa = PBXNativeTarget;
			buildConfigurationList = 710000000000000000000003;
			buildPhases = (
				420000000000000000000002,
				410000000000000000000001,
			);
			dependencies = (510000000000000000000001,);
			name = Canary1_iOSMetalApp;
			productName = Canary1_iOSMetalApp;
			productReference = 210000000000000000000011;
			productType = "com.apple.product-type.application";
		};
/* End PBXNativeTarget section */

/* Begin XCBuildConfiguration section */
		810000000000000000000001 /* Release */ = {
			isa = XCBuildConfiguration;
			buildSettings = {
				CLANG_CXX_LANGUAGE_STANDARD = "c++20";
				CLANG_ENABLE_OBJC_ARC = YES;
				IPHONEOS_DEPLOYMENT_TARGET = 15.0;
				SDKROOT = iphoneos;
				HEADER_SEARCH_PATHS = ("$(PROJECT_DIR)/Core");
			};
			name = Release;
		};
		810000000000000000000002 /* Release */ = {
			isa = XCBuildConfiguration;
			buildSettings = {
				PRODUCT_NAME = CanaryCore;
			};
			name = Release;
		};
		810000000000000000000003 /* Release */ = {
			isa = XCBuildConfiguration;
			buildSettings = {
				PRODUCT_NAME = Canary1_iOSMetalApp;
				PRODUCT_BUNDLE_IDENTIFIER = com.xcross.canary1.iosmetal;
				MARKETING_VERSION = 1.0.0;
				CURRENT_PROJECT_VERSION = 101;
			};
			name = Release;
		};
/* End XCBuildConfiguration section */

/* Begin XCConfigurationList section */
		710000000000000000000001 = {
			isa = XCConfigurationList;
			buildConfigurations = (810000000000000000000001,);
			defaultConfigurationName = Release;
		};
		710000000000000000000002 = {
			isa = XCConfigurationList;
			buildConfigurations = (810000000000000000000002,);
			defaultConfigurationName = Release;
		};
		710000000000000000000003 = {
			isa = XCConfigurationList;
			buildConfigurations = (810000000000000000000003,);
			defaultConfigurationName = Release;
		};
/* End XCConfigurationList section */

/* Begin PBXProject section */
		910000000000000000000001 = {
			isa = PBXProject;
			buildConfigurationList = 710000000000000000000001;
			mainGroup = 310000000000000000000001;
			targets = (
				610000000000000000000001,
				610000000000000000000002,
			);
		};
/* End PBXProject section */
	};
	rootObject = 910000000000000000000001;
}
""")
    return base / "Canary1_iOSMetalApp.xcodeproj"


# ============================================================================
# Canary 2: Universal (arm64 + x86_64) macOS Cocoa + Metal GUI App -> .app + .dmg
# ============================================================================

def create_canary2_macos_universal() -> Path:
    base = CANARIES_DIR / "Canary2_MacUniversalApp"
    write_text(base / "Sources" / "main.mm", r"""
#import <Cocoa/Cocoa.h>
#import <Metal/Metal.h>
#import <QuartzCore/CAMetalLayer.h>

#include <atomic>
#include <cmath>
#include <cstdint>
#include <iostream>
#include <span>
#include <stdexcept>
#include <string>
#include <vector>

static const char* current_arch() {
#if defined(__aarch64__)
    return "arm64 (Apple Silicon Native)";
#elif defined(__x86_64__)
    return "x86_64 (Rosetta 2)";
#else
    return "unknown";
#endif
}

static uint64_t run_metal_compute(id<MTLDevice> device, bool &okOut) {
    okOut = false;
    if (!device) return 0;
    NSString *src = @R"(
        #include <metal_stdlib>
        using namespace metal;
        kernel void mac_vec_fma(
            device const float* a [[buffer(0)]],
            device const float* b [[buffer(1)]],
            device float* out     [[buffer(2)]],
            uint id               [[thread_position_in_grid]]) {
            out[id] = a[id] * 3.0f + b[id];
        }
    )";
    NSError *err = nil;
    id<MTLLibrary> lib = [device newLibraryWithSource:src options:nil error:&err];
    if (!lib) return 0;
    id<MTLFunction> fn = [lib newFunctionWithName:@"mac_vec_fma"];
    id<MTLComputePipelineState> pso = [device newComputePipelineStateWithFunction:fn error:&err];
    if (!pso) return 0;

    constexpr NSUInteger N = 1024;
    id<MTLBuffer> bufA = [device newBufferWithLength:N * sizeof(float) options:MTLResourceStorageModeShared];
    id<MTLBuffer> bufB = [device newBufferWithLength:N * sizeof(float) options:MTLResourceStorageModeShared];
    id<MTLBuffer> bufOut = [device newBufferWithLength:N * sizeof(float) options:MTLResourceStorageModeShared];
    float *a = static_cast<float *>(bufA.contents);
    float *b = static_cast<float *>(bufB.contents);
    for (NSUInteger i = 0; i < N; ++i) { a[i] = float(i); b[i] = float(i) * 0.5f; }

    id<MTLCommandQueue> q = [device newCommandQueue];
    id<MTLCommandBuffer> cb = [q commandBuffer];
    id<MTLComputeCommandEncoder> enc = [cb computeCommandEncoder];
    [enc setComputePipelineState:pso];
    [enc setBuffer:bufA offset:0 atIndex:0];
    [enc setBuffer:bufB offset:0 atIndex:1];
    [enc setBuffer:bufOut offset:0 atIndex:2];
    [enc dispatchThreads:MTLSizeMake(N, 1, 1)
         threadsPerThreadgroup:MTLSizeMake(std::min<NSUInteger>(pso.maxTotalThreadsPerThreadgroup, 64), 1, 1)];
    [enc endEncoding];
    [cb commit];
    [cb waitUntilCompleted];

    const float *out = static_cast<const float *>(bufOut.contents);
    double sum = 0.0;
    for (NSUInteger i = 0; i < N; ++i) {
        if (std::fabs(out[i] - float(i) * 3.5f) > 1e-3f) return 0;
        sum += out[i];
    }
    okOut = true;
    return static_cast<uint64_t>(sum);
}

@interface CanaryMacMetalView : NSView
@property (strong, nonatomic) id<MTLDevice> device;
@property (strong, nonatomic) id<MTLCommandQueue> queue;
@property (strong, nonatomic) CAMetalLayer *metalLayer;
@property (assign, nonatomic) double phase;
@property (assign, nonatomic) uint64_t frames;
- (void)tickRender;
@end

@implementation CanaryMacMetalView
- (instancetype)initWithFrame:(NSRect)frameRect {
    self = [super initWithFrame:frameRect];
    if (self) {
        self.wantsLayer = YES;
        self.metalLayer = [CAMetalLayer layer];
        self.device = MTLCreateSystemDefaultDevice();
        self.queue = [self.device newCommandQueue];
        self.metalLayer.device = self.device;
        self.metalLayer.pixelFormat = MTLPixelFormatBGRA8Unorm;
        self.metalLayer.framebufferOnly = YES;
        self.layer = self.metalLayer;
    }
    return self;
}
- (void)setFrameSize:(NSSize)newSize {
    [super setFrameSize:newSize];
    CGFloat scale = self.window ? self.window.backingScaleFactor : 2.0;
    self.metalLayer.contentsScale = scale;
    self.metalLayer.drawableSize = CGSizeMake(newSize.width * scale, newSize.height * scale);
}
- (void)tickRender {
    @autoreleasepool {
        id<CAMetalDrawable> drawable = [self.metalLayer nextDrawable];
        if (!drawable) return;
        self.phase += 0.06;
        self.frames += 1;
        double r = 0.12 + 0.10 * std::sin(self.phase);
        double g = 0.24 + 0.16 * std::sin(self.phase + 2.0);
        double b = 0.44 + 0.22 * std::sin(self.phase + 4.0);
        MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor renderPassDescriptor];
        rp.colorAttachments[0].texture = drawable.texture;
        rp.colorAttachments[0].loadAction = MTLLoadActionClear;
        rp.colorAttachments[0].storeAction = MTLStoreActionStore;
        rp.colorAttachments[0].clearColor = MTLClearColorMake(r, g, b, 1.0);
        id<MTLCommandBuffer> cb = [self.queue commandBuffer];
        id<MTLRenderCommandEncoder> enc = [cb renderCommandEncoderWithDescriptor:rp];
        [enc endEncoding];
        [cb presentDrawable:drawable];
        [cb commit];
    }
}
@end

@interface CanaryMacAppDelegate : NSObject <NSApplicationDelegate>
@property (strong, nonatomic) NSWindow *window;
@property (strong, nonatomic) CanaryMacMetalView *metalView;
@property (strong, nonatomic) NSTextField *frameLabel;
@property (strong, nonatomic) NSTimer *timer;
@end

@implementation CanaryMacAppDelegate
- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    (void)notification;
    id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
    bool metalOk = false;
    uint64_t checksum = run_metal_compute(dev, metalOk);
    bool avail13 = false;
    if (@available(macOS 13.0, *)) avail13 = true;

    NSRect frame = NSMakeRect(80, 120, 620, 360);
    self.window = [[NSWindow alloc] initWithContentRect:frame
                                              styleMask:(NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskMiniaturizable | NSWindowStyleMaskResizable)
                                                backing:NSBackingStoreBuffered
                                                  defer:NO];
    self.window.title = @"XCodeCross Canary 2 — Universal macOS .app / .dmg";
    self.metalView = [[CanaryMacMetalView alloc] initWithFrame:frame];
    self.window.contentView = self.metalView;

    NSBox *card = [[NSBox alloc] initWithFrame:NSMakeRect(28, 36, 564, 288)];
    card.boxType = NSBoxCustom;
    card.cornerRadius = 14.0;
    card.fillColor = [NSColor colorWithRed:0.05 green:0.08 blue:0.15 alpha:0.88];
    card.borderColor = [NSColor colorWithRed:0.32 green:0.82 blue:1.0 alpha:0.95];
    card.borderWidth = 2.0;

    NSTextField *hdr = [NSTextField labelWithString:@"XCodeCross Windows -> macOS Universal App"];
    hdr.frame = NSMakeRect(20, 232, 520, 34);
    hdr.font = [NSFont boldSystemFontOfSize:21];
    hdr.textColor = [NSColor colorWithRed:0.42 green:0.88 blue:1.0 alpha:1.0];
    [card addSubview:hdr];

    NSString *osVer = [[NSProcessInfo processInfo] operatingSystemVersionString];
    NSString *body = [NSString stringWithFormat:
        @"Project   : Generic .xcodeproj (PBXNativeTarget)\n"
        @"Arch      : %s\n"
        @"macOS     : %@ (@available13=%d)\n"
        @"Metal GPU : %@  Compute=%s (checksum=%llu)\n"
        @"Signing   : rcodesign Hardened Runtime + Native UDZO .dmg",
        current_arch(), osVer, avail13 ? 1 : 0,
        dev ? [dev name] : @"None", metalOk ? "PASS" : "FAIL",
        static_cast<unsigned long long>(checksum)];

    NSTextField *details = [NSTextField wrappingLabelWithString:body];
    details.frame = NSMakeRect(20, 74, 524, 148);
    details.font = [NSFont monospacedSystemFontOfSize:13 weight:NSFontWeightMedium];
    details.textColor = [NSColor whiteColor];
    [card addSubview:details];

    self.frameLabel = [NSTextField labelWithString:@"Metal Live Frames: 0 [RUNNING]"];
    self.frameLabel.frame = NSMakeRect(20, 24, 520, 30);
    self.frameLabel.font = [NSFont monospacedSystemFontOfSize:15 weight:NSFontWeightBold];
    self.frameLabel.textColor = [NSColor colorWithRed:0.40 green:1.0 blue:0.62 alpha:1.0];
    [card addSubview:self.frameLabel];

    [self.metalView addSubview:card];
    [self.window makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];

    [self.metalView tickRender];
    self.timer = [NSTimer scheduledTimerWithTimeInterval:1.0 / 30.0 repeats:YES block:^(NSTimer * _Nonnull t) {
        (void)t;
        [self.metalView tickRender];
        self.frameLabel.stringValue = [NSString stringWithFormat:@"Metal Live Frames: %llu [OK]",
                                       static_cast<unsigned long long>(self.metalView.frames)];
    }];
}
- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(NSApplication *)sender {
    (void)sender;
    return YES;
}
@end

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        // Headless self-test mode for automated SSH verification (both arm64 & Rosetta x86_64)
        for (int i = 1; i < argc; ++i) {
            if (std::string(argv[i]) == "--self-test") {
                id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
                bool ok = false;
                uint64_t sum = run_metal_compute(dev, ok);
                std::cout << "CANARY2_SELFTEST arch=" << current_arch()
                          << " metal=" << (ok ? "PASS" : "FAIL")
                          << " checksum=" << sum << "\n";
                return ok ? 0 : 2;
            }
        }
        NSApplication *app = [NSApplication sharedApplication];
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];
        CanaryMacAppDelegate *del = [[CanaryMacAppDelegate alloc] init];
        app.delegate = del;
        [app run];
        return 0;
    }
}
""")
    write_text(base / "Canary2_MacUniversalApp.xcodeproj" / "project.pbxproj", """
// !$*UTF8*$!
{
	archiveVersion = 1;
	classes = {};
	objectVersion = 56;
	objects = {
		120000000000000000000001 = {isa = PBXBuildFile; fileRef = 220000000000000000000001; };
		120000000000000000000002 = {isa = PBXBuildFile; fileRef = 220000000000000000000010; };
		120000000000000000000003 = {isa = PBXBuildFile; fileRef = 220000000000000000000011; };
		120000000000000000000004 = {isa = PBXBuildFile; fileRef = 220000000000000000000012; };

		220000000000000000000001 = {isa = PBXFileReference; path = main.mm; sourceTree = "<group>"; };
		220000000000000000000009 = {isa = PBXFileReference; explicitFileType = wrapper.application; path = Canary2_MacUniversalApp.app; sourceTree = BUILT_PRODUCTS_DIR; };
		220000000000000000000010 = {isa = PBXFileReference; path = System/Library/Frameworks/Cocoa.framework; sourceTree = SDKROOT; };
		220000000000000000000011 = {isa = PBXFileReference; path = System/Library/Frameworks/Metal.framework; sourceTree = SDKROOT; };
		220000000000000000000012 = {isa = PBXFileReference; path = System/Library/Frameworks/QuartzCore.framework; sourceTree = SDKROOT; };

		320000000000000000000001 = {isa = PBXGroup; children = (320000000000000000000002,); sourceTree = "<group>"; };
		320000000000000000000002 = {isa = PBXGroup; children = (220000000000000000000001,); path = Sources; sourceTree = "<group>"; };

		420000000000000000000010 = {isa = PBXSourcesBuildPhase; files = (120000000000000000000001,); };
		420000000000000000000011 = {isa = PBXFrameworksBuildPhase; files = (120000000000000000000002, 120000000000000000000003, 120000000000000000000004,); };

		620000000000000000000001 = {
			isa = PBXNativeTarget;
			buildConfigurationList = 720000000000000000000002;
			buildPhases = (420000000000000000000010, 420000000000000000000011,);
			dependencies = ();
			name = Canary2_MacUniversalApp;
			productName = Canary2_MacUniversalApp;
			productReference = 220000000000000000000009;
			productType = "com.apple.product-type.application";
		};

		820000000000000000000001 = {
			isa = XCBuildConfiguration;
			buildSettings = {
				CLANG_CXX_LANGUAGE_STANDARD = "c++20";
				CLANG_ENABLE_OBJC_ARC = YES;
				MACOSX_DEPLOYMENT_TARGET = 13.0;
				SDKROOT = macosx;
				ARCHS = "arm64 x86_64";
			};
			name = Release;
		};
		820000000000000000000002 = {
			isa = XCBuildConfiguration;
			buildSettings = {
				PRODUCT_NAME = Canary2_MacUniversalApp;
				PRODUCT_BUNDLE_IDENTIFIER = com.xcross.canary2.macuniversal;
				ENABLE_HARDENED_RUNTIME = YES;
				MARKETING_VERSION = 1.0.0;
				CURRENT_PROJECT_VERSION = 201;
			};
			name = Release;
		};

		720000000000000000000001 = {isa = XCConfigurationList; buildConfigurations = (820000000000000000000001,); defaultConfigurationName = Release; };
		720000000000000000000002 = {isa = XCConfigurationList; buildConfigurations = (820000000000000000000002,); defaultConfigurationName = Release; };
		920000000000000000000001 = {isa = PBXProject; buildConfigurationList = 720000000000000000000001; mainGroup = 320000000000000000000001; targets = (620000000000000000000001,); };
	};
	rootObject = 920000000000000000000001;
}
""")
    return base / "Canary2_MacUniversalApp.xcodeproj"


# ============================================================================
# Canary 3: Multi-slice .xcframework + embedded @rpath .dylib + Entitlements
# ============================================================================

def create_canary3_xcframework() -> Path:
    base = CANARIES_DIR / "Canary3_XCFrameworkApp"
    # 1) Create XCFramework source & build multi-slice XCrossMath.xcframework on Windows!
    vendor = base / "Vendor"
    write_text(vendor / "xcross_math.h", """
#pragma once
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
uint64_t xcross_math_mix(uint64_t a, uint64_t b);
#ifdef __cplusplus
}
#endif
""")
    write_text(vendor / "xcross_math.c", """
#include "xcross_math.h"
uint64_t xcross_math_mix(uint64_t a, uint64_t b) {
    return (a * 31ULL) + (b * 17ULL) + 7ULL;
}
""")
    # Build XCrossMath.xcframework (macos-arm64_x86_64, ios-arm64, ios-arm64-simulator)
    xcfw = vendor / "XCrossMath.xcframework"
    if xcfw.exists():
        shutil.rmtree(xcfw)

    cc = str(ROOT / "bin" / "xcross-cc.exe")
    libtool = str(ROOT / "bin" / "xcross-libtool.exe")
    lipo = str(ROOT / "bin" / "xcross-lipo.exe")
    src_c = str(vendor / "xcross_math.c")

    # macOS universal static slice
    mac_dir = xcfw / "macos-arm64_x86_64"
    (mac_dir / "Headers").mkdir(parents=True, exist_ok=True)
    shutil.copy2(vendor / "xcross_math.h", mac_dir / "Headers" / "xcross_math.h")
    subprocess.run([cc, "-arch", "arm64", "-mmacosx-version-min=13.0", "-c", "-O2", src_c, "-o", str(mac_dir / "m_arm64.o")], check=True)
    subprocess.run([cc, "-arch", "x86_64", "-mmacosx-version-min=13.0", "-c", "-O2", src_c, "-o", str(mac_dir / "m_x64.o")], check=True)
    subprocess.run([libtool, "-static", "-o", str(mac_dir / "lib_arm64.a"), str(mac_dir / "m_arm64.o")], check=True)
    subprocess.run([libtool, "-static", "-o", str(mac_dir / "lib_x64.a"), str(mac_dir / "m_x64.o")], check=True)
    subprocess.run([lipo, "-create", str(mac_dir / "lib_arm64.a"), str(mac_dir / "lib_x64.a"), "-output", str(mac_dir / "libXCrossMath.a")], check=True)
    for tmp in ("m_arm64.o", "m_x64.o", "lib_arm64.a", "lib_x64.a"):
        (mac_dir / tmp).unlink(missing_ok=True)

    # iOS device arm64 slice
    ios_dir = xcfw / "ios-arm64"
    (ios_dir / "Headers").mkdir(parents=True, exist_ok=True)
    shutil.copy2(vendor / "xcross_math.h", ios_dir / "Headers" / "xcross_math.h")
    subprocess.run([cc, "-arch", "arm64", "-miphoneos-version-min=15.0", "-c", "-O2", src_c, "-o", str(ios_dir / "i.o")], check=True)
    subprocess.run([libtool, "-static", "-o", str(ios_dir / "libXCrossMath.a"), str(ios_dir / "i.o")], check=True)
    (ios_dir / "i.o").unlink(missing_ok=True)

    # iOS simulator arm64 slice
    sim_dir = xcfw / "ios-arm64-simulator"
    (sim_dir / "Headers").mkdir(parents=True, exist_ok=True)
    shutil.copy2(vendor / "xcross_math.h", sim_dir / "Headers" / "xcross_math.h")
    subprocess.run([cc, "-arch", "arm64", "-mios-simulator-version-min=15.0", "-c", "-O2", src_c, "-o", str(sim_dir / "s.o")], check=True)
    subprocess.run([libtool, "-static", "-o", str(sim_dir / "libXCrossMath.a"), str(sim_dir / "s.o")], check=True)
    (sim_dir / "s.o").unlink(missing_ok=True)

    xcfw_plist = {
        "CFBundlePackageType": "XFWK",
        "XCFrameworkFormatVersion": "1.0",
        "AvailableLibraries": [
            {
                "BinaryPath": "libXCrossMath.a",
                "HeadersPath": "Headers",
                "LibraryIdentifier": "macos-arm64_x86_64",
                "LibraryPath": "libXCrossMath.a",
                "SupportedArchitectures": ["arm64", "x86_64"],
                "SupportedPlatform": "macos",
            },
            {
                "BinaryPath": "libXCrossMath.a",
                "HeadersPath": "Headers",
                "LibraryIdentifier": "ios-arm64",
                "LibraryPath": "libXCrossMath.a",
                "SupportedArchitectures": ["arm64"],
                "SupportedPlatform": "ios",
            },
            {
                "BinaryPath": "libXCrossMath.a",
                "HeadersPath": "Headers",
                "LibraryIdentifier": "ios-arm64-simulator",
                "LibraryPath": "libXCrossMath.a",
                "SupportedArchitectures": ["arm64"],
                "SupportedPlatform": "ios",
                "SupportedPlatformVariant": "simulator",
            },
        ],
    }
    with open(xcfw / "Info.plist", "wb") as f:
        plistlib.dump(xcfw_plist, f, fmt=plistlib.FMT_XML)

    # 2) Dynamic plugin library target (embedded into Contents/Frameworks)
    write_text(base / "DynPlugin" / "xcross_dyn.h", """
#pragma once
#ifdef __cplusplus
extern "C" {
#endif
__attribute__((visibility("default"))) const char* xcross_dyn_banner(void);
#ifdef __cplusplus
}
#endif
""")
    write_text(base / "DynPlugin" / "xcross_dyn.c", """
#include "xcross_dyn.h"
const char* xcross_dyn_banner(void) {
    return "XCrossDyn_RPATH_OK_v1";
}
""")
    # 3) Entitlements file
    write_text(base / "Canary3.entitlements", """
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>com.apple.security.cs.allow-jit</key>
	<false/>
	<key>com.apple.security.cs.disable-library-validation</key>
	<true/>
	<key>com.apple.security.network.client</key>
	<true/>
</dict>
</plist>
""")
    # 4) Main macOS app consuming BOTH XCrossMath.xcframework and embedded @rpath libXCrossDyn.dylib
    write_text(base / "App" / "main.mm", r"""
#import <Foundation/Foundation.h>
#include "xcross_math.h"
#include "xcross_dyn.h"
#include <iostream>

int main() {
    @autoreleasepool {
        uint64_t val = xcross_math_mix(10, 20); // 310 + 340 + 7 = 657
        const char* dyn = xcross_dyn_banner();
        std::cout << "CANARY3_XCFW_OK math=" << val << " dyn=" << dyn << "\n";
        return (val == 657) ? 0 : 1;
    }
}
""")
    write_text(base / "Canary3_XCFrameworkApp.xcodeproj" / "project.pbxproj", """
// !$*UTF8*$!
{
	archiveVersion = 1;
	classes = {};
	objectVersion = 56;
	objects = {
		130000000000000000000001 = {isa = PBXBuildFile; fileRef = 230000000000000000000001; };
		130000000000000000000002 = {isa = PBXBuildFile; fileRef = 230000000000000000000002; };
		130000000000000000000003 = {isa = PBXBuildFile; fileRef = 230000000000000000000003; };
		130000000000000000000004 = {isa = PBXBuildFile; fileRef = 230000000000000000000010; };
		130000000000000000000005 = {isa = PBXBuildFile; fileRef = 230000000000000000000010; };
		130000000000000000000006 = {isa = PBXBuildFile; fileRef = 230000000000000000000020; };

		230000000000000000000001 = {isa = PBXFileReference; path = xcross_dyn.c; sourceTree = "<group>"; };
		230000000000000000000002 = {isa = PBXFileReference; path = main.mm; sourceTree = "<group>"; };
		230000000000000000000003 = {isa = PBXFileReference; path = Vendor/XCrossMath.xcframework; sourceTree = SOURCE_ROOT; };
		230000000000000000000010 = {isa = PBXFileReference; explicitFileType = "compiled.mach-o.dylib"; path = libXCrossDyn.dylib; sourceTree = BUILT_PRODUCTS_DIR; };
		230000000000000000000011 = {isa = PBXFileReference; explicitFileType = wrapper.application; path = Canary3_XCFrameworkApp.app; sourceTree = BUILT_PRODUCTS_DIR; };
		230000000000000000000020 = {isa = PBXFileReference; path = System/Library/Frameworks/Foundation.framework; sourceTree = SDKROOT; };

		330000000000000000000001 = {isa = PBXGroup; children = (330000000000000000000002, 330000000000000000000003, 230000000000000000000003,); sourceTree = "<group>"; };
		330000000000000000000002 = {isa = PBXGroup; children = (230000000000000000000001,); path = DynPlugin; sourceTree = "<group>"; };
		330000000000000000000003 = {isa = PBXGroup; children = (230000000000000000000002,); path = App; sourceTree = "<group>"; };

		430000000000000000000001 = {isa = PBXSourcesBuildPhase; files = (130000000000000000000001,); };
		430000000000000000000002 = {isa = PBXSourcesBuildPhase; files = (130000000000000000000002,); };
		430000000000000000000003 = {isa = PBXFrameworksBuildPhase; files = (130000000000000000000003, 130000000000000000000004, 130000000000000000000006,); };
		430000000000000000000004 = {isa = PBXCopyFilesBuildPhase; dstPath = ""; dstSubfolderSpec = 10; files = (130000000000000000000005,); name = "Embed Frameworks"; };

		530000000000000000000001 = {isa = PBXTargetDependency; target = 630000000000000000000001; };

		630000000000000000000001 = {
			isa = PBXNativeTarget;
			buildConfigurationList = 730000000000000000000002;
			buildPhases = (430000000000000000000001,);
			dependencies = ();
			name = XCrossDyn;
			productName = XCrossDyn;
			productReference = 230000000000000000000010;
			productType = "com.apple.product-type.library.dynamic";
		};
		630000000000000000000002 = {
			isa = PBXNativeTarget;
			buildConfigurationList = 730000000000000000000003;
			buildPhases = (430000000000000000000002, 430000000000000000000003, 430000000000000000000004,);
			dependencies = (530000000000000000000001,);
			name = Canary3_XCFrameworkApp;
			productName = Canary3_XCFrameworkApp;
			productReference = 230000000000000000000011;
			productType = "com.apple.product-type.application";
		};

		830000000000000000000001 = {
			isa = XCBuildConfiguration;
			buildSettings = {
				CLANG_CXX_LANGUAGE_STANDARD = "c++20";
				CLANG_ENABLE_OBJC_ARC = YES;
				MACOSX_DEPLOYMENT_TARGET = 13.0;
				SDKROOT = macosx;
				ARCHS = "arm64 x86_64";
				HEADER_SEARCH_PATHS = ("$(PROJECT_DIR)/DynPlugin");
			};
			name = Release;
		};
		830000000000000000000002 = {isa = XCBuildConfiguration; buildSettings = { PRODUCT_NAME = XCrossDyn; }; name = Release; };
		830000000000000000000003 = {
			isa = XCBuildConfiguration;
			buildSettings = {
				PRODUCT_NAME = Canary3_XCFrameworkApp;
				PRODUCT_BUNDLE_IDENTIFIER = com.xcross.canary3.xcfw;
				CODE_SIGN_ENTITLEMENTS = Canary3.entitlements;
				ENABLE_HARDENED_RUNTIME = YES;
			};
			name = Release;
		};

		730000000000000000000001 = {isa = XCConfigurationList; buildConfigurations = (830000000000000000000001,); defaultConfigurationName = Release; };
		730000000000000000000002 = {isa = XCConfigurationList; buildConfigurations = (830000000000000000000002,); defaultConfigurationName = Release; };
		730000000000000000000003 = {isa = XCConfigurationList; buildConfigurations = (830000000000000000000003,); defaultConfigurationName = Release; };
		930000000000000000000001 = {isa = PBXProject; buildConfigurationList = 730000000000000000000001; mainGroup = 330000000000000000000001; targets = (630000000000000000000001, 630000000000000000000002,); };
	};
	rootObject = 930000000000000000000001;
}
""")
    return base / "Canary3_XCFrameworkApp.xcodeproj"


# ============================================================================
# Canary 4: Xcode 16 PBXFileSystemSynchronizedRootGroup + 2-level .xcconfig
# ============================================================================

def create_canary4_xcode16_modern() -> Path:
    base = CANARIES_DIR / "Canary4_Xcode16Modern"
    write_text(base / "Configs" / "Base.xcconfig", """
// Base project configuration
CLANG_CXX_LANGUAGE_STANDARD = c++20
CLANG_ENABLE_OBJC_ARC = YES
GCC_PREPROCESSOR_DEFINITIONS = XCROSS_BASE_DEF=100
MACOSX_DEPLOYMENT_TARGET[sdk=macosx*] = 13.0
""")
    write_text(base / "Configs" / "Release.xcconfig", """
#include "Base.xcconfig"
#include? "NonExistentOptional.xcconfig"

GCC_PREPROCESSOR_DEFINITIONS = $(inherited) XCROSS_RELEASE_DEF=23
GCC_PREPROCESSOR_DEFINITIONS[sdk=macosx*] = $(inherited) XCROSS_MAC_COND=7
OTHER_CPLUSPLUSFLAGS[arch=arm64] = -DXCROSS_ARM64_COND=1
PRODUCT_BUNDLE_IDENTIFIER = com.xcross.canary4.$(TARGET_NAME:lower)
""")
    write_text(base / "Sources" / "feature.hpp", """
#pragma once
int sync_feature_value();
""")
    write_text(base / "Sources" / "feature.cpp", """
#include "feature.hpp"
#ifndef XCROSS_SYNC_FLAG
#error "Expected per-file additionalCompilerFlagsByRelativePath XCROSS_SYNC_FLAG!"
#endif
int sync_feature_value() {
    return XCROSS_BASE_DEF + XCROSS_RELEASE_DEF + XCROSS_MAC_COND + XCROSS_SYNC_FLAG;
}
""")
    # Intentionally broken file excluded via PBXFileSystemSynchronizedBuildFileExceptionSet!
    write_text(base / "Sources" / "ExcludedBroken.cpp", """
#error "ExcludedBroken.cpp MUST be excluded by PBXFileSystemSynchronizedBuildFileExceptionSet!"
""")
    write_text(base / "Sources" / "main.mm", r"""
#import <Foundation/Foundation.h>
#include "feature.hpp"
#include <iostream>

int main() {
    @autoreleasepool {
        int total = sync_feature_value(); // 100 + 23 + 7 + 42 = 172
#ifdef XCROSS_ARM64_COND
        int arm_cond = XCROSS_ARM64_COND;
#else
        int arm_cond = 0;
#endif
        std::cout << "CANARY4_XCODE16_OK total=" << total << " arm_cond=" << arm_cond << "\n";
        return (total == 172) ? 0 : 1;
    }
}
""")
    write_text(base / "Canary4_Xcode16Modern.xcodeproj" / "project.pbxproj", """
// !$*UTF8*$!
{
	archiveVersion = 1;
	classes = {};
	objectVersion = 77;
	objects = {
		140000000000000000000001 = {isa = PBXBuildFile; fileRef = 240000000000000000000020; };

		240000000000000000000001 = {isa = PBXFileReference; path = Configs/Release.xcconfig; sourceTree = SOURCE_ROOT; };
		240000000000000000000010 = {isa = PBXFileReference; explicitFileType = "compiled.mach-o.executable"; path = Canary4_Xcode16Modern; sourceTree = BUILT_PRODUCTS_DIR; };
		240000000000000000000020 = {isa = PBXFileReference; path = System/Library/Frameworks/Foundation.framework; sourceTree = SDKROOT; };

		340000000000000000000001 = {
			isa = PBXGroup;
			children = (
				340000000000000000000002,
				240000000000000000000001,
			);
			sourceTree = "<group>";
		};
		340000000000000000000002 /* Sources (Xcode 16 Synchronized Folder) */ = {
			isa = PBXFileSystemSynchronizedRootGroup;
			exceptions = (340000000000000000000003,);
			path = Sources;
			sourceTree = "<group>";
		};
		340000000000000000000003 = {
			isa = PBXFileSystemSynchronizedBuildFileExceptionSet;
			additionalCompilerFlagsByRelativePath = {
				feature.cpp = "-DXCROSS_SYNC_FLAG=42";
			};
			membershipExceptions = (
				ExcludedBroken.cpp,
			);
			target = 640000000000000000000001;
		};

		440000000000000000000001 = {isa = PBXSourcesBuildPhase; files = (); };
		440000000000000000000002 = {isa = PBXFrameworksBuildPhase; files = (140000000000000000000001,); };

		640000000000000000000001 = {
			isa = PBXNativeTarget;
			buildConfigurationList = 740000000000000000000002;
			buildPhases = (440000000000000000000001, 440000000000000000000002,);
			dependencies = ();
			fileSystemSynchronizedGroups = (340000000000000000000002,);
			name = Canary4_Xcode16Modern;
			productName = Canary4_Xcode16Modern;
			productReference = 240000000000000000000010;
			productType = "com.apple.product-type.tool";
		};

		840000000000000000000001 = {
			isa = XCBuildConfiguration;
			baseConfigurationReference = 240000000000000000000001;
			buildSettings = {
				SDKROOT = macosx;
			};
			name = Release;
		};
		840000000000000000000002 = {
			isa = XCBuildConfiguration;
			buildSettings = {
				PRODUCT_NAME = Canary4_Xcode16Modern;
			};
			name = Release;
		};

		740000000000000000000001 = {isa = XCConfigurationList; buildConfigurations = (840000000000000000000001,); defaultConfigurationName = Release; };
		740000000000000000000002 = {isa = XCConfigurationList; buildConfigurations = (840000000000000000000002,); defaultConfigurationName = Release; };
		940000000000000000000001 = {isa = PBXProject; buildConfigurationList = 740000000000000000000001; mainGroup = 340000000000000000000001; targets = (640000000000000000000001,); };
	};
	rootObject = 940000000000000000000001;
}
""")
    return base / "Canary4_Xcode16Modern.xcodeproj"


def main() -> int:
    p1 = create_canary1_ios()
    p2 = create_canary2_macos_universal()
    p3 = create_canary3_xcframework()
    p4 = create_canary4_xcode16_modern()
    print("[OK] Initialized 4 generic Xcode Canary projects:")
    for p in (p1, p2, p3, p4):
        print(f"  - {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

/*
 * Read-only Objective-C runtime ABI probe for iOS 26 / RootHide diagnostics.
 *
 * Strictly read-only: loads frameworks via dlopen() and inspects class,
 * selector, method_getTypeEncoding(), protocol_getMethodDescription(), and
 * dlsym() metadata ONLY. NEVER instantiates private classes or invokes any
 * private method (neither getters nor setters).
 */
#import <Foundation/Foundation.h>
#import <dlfcn.h>
#import <objc/runtime.h>
#import <stdio.h>
#import <string.h>
#import <sys/sysctl.h>
#import <unistd.h>
#include "../common/RootHidePaths.h"

typedef struct {
    const char *service;
    const char *framework;
    const char *class_name;
    const char *selector;
    BOOL class_method;
    const char *expected_encoding;
    const char *context;
} ABIExpectation;

static const ABIExpectation kBaseline[] = {
    /* SpringBoard / ElleKit (SpringBridge.m) */
    {"settings.low_power", NULL, "_PMLowPowerMode", "sharedInstance", YES, "@16@0:8", "SpringBoard"},
    {"settings.low_power", NULL, "_PMLowPowerMode", "getPowerMode", NO, "q16@0:8", "SpringBoard"},
    {"settings.low_power", NULL, "_PMLowPowerMode", "setPowerMode:fromSource:", NO, "B32@0:8q16@24", "SpringBoard"},
    {"settings.orientation_lock", NULL, "SBOrientationLockManager", "sharedInstance", YES, "@16@0:8", "SpringBoard"},
    {"settings.orientation_lock", NULL, "SBOrientationLockManager", "isUserLocked", NO, "B16@0:8", "SpringBoard"},
    {"settings.orientation_lock", NULL, "SBOrientationLockManager", "lock", NO, "v16@0:8", "SpringBoard"},
    {"settings.orientation_lock", NULL, "SBOrientationLockManager", "unlock", NO, "v16@0:8", "SpringBoard"},
    {"settings.wifi", NULL, "HSWiFiManager", "sharedWiFiManager", YES, "@16@0:8", "SpringBoard"},
    {"settings.wifi", NULL, "HSWiFiManager", "isWiFiEnabled", NO, "B16@0:8", "SpringBoard"},
    {"settings.wifi", NULL, "HSWiFiManager", "isWiFiAssociated", NO, "B16@0:8", "SpringBoard"},
    {"settings.bluetooth", "/System/Library/PrivateFrameworks/BluetoothManager.framework/BluetoothManager", "BluetoothManager", "enabled", NO, "B16@0:8", "any"},
    {"settings.airplane", "/System/Library/PrivateFrameworks/AppSupport.framework/AppSupport", "RadiosPreferences", "airplaneMode", NO, "B16@0:8", "any"},
    /* Optional codex/direct-ios-settings candidate probe */
    {"settings.flashlight.probe", NULL, "SBUIFlashlightController", "sharedInstance", YES, "@16@0:8", "SpringBoard"},
    /* Direct settings (settings.m) */
    {"settings.volume", "/System/Library/PrivateFrameworks/Celestial.framework/Celestial", "AVSystemController", "sharedAVSystemController", YES, "@16@0:8", "any"},
    {"settings.volume", "/System/Library/PrivateFrameworks/Celestial.framework/Celestial", "AVSystemController", "getVolume:forCategory:", NO, "B32@0:8^f16@24", "any"},
    {"settings.volume", "/System/Library/PrivateFrameworks/Celestial.framework/Celestial", "AVSystemController", "setVolumeTo:forCategory:", NO, "B28@0:8f16@20", "any"},
    {"settings.brightness", "/System/Library/PrivateFrameworks/CoreBrightness.framework/CoreBrightness", "BrightnessSystemClient", "copyPropertyForKey:", NO, "@24@0:8@16", "any"},
    {"settings.brightness", "/System/Library/PrivateFrameworks/CoreBrightness.framework/CoreBrightness", "BrightnessSystemClient", "setProperty:forKey:", NO, "B32@0:8@16@24", "any"},
    /* Alarms (AlarmsBridge.m) */
    {"alarms", "/System/Library/PrivateFrameworks/MobileTimer.framework/MobileTimer", "MTAlarmManager", "alarmsSync", NO, "@16@0:8", "any"},
    {"alarms", "/System/Library/PrivateFrameworks/MobileTimer.framework/MobileTimer", "MTAlarmManager", "addAlarm:", NO, "@24@0:8@16", "any"},
    {"alarms", "/System/Library/PrivateFrameworks/MobileTimer.framework/MobileTimer", "MTAlarmManager", "updateAlarm:", NO, "@24@0:8@16", "any"},
    {"alarms", "/System/Library/PrivateFrameworks/MobileTimer.framework/MobileTimer", "MTAlarmManager", "removeAlarm:", NO, "@24@0:8@16", "any"},
    {"alarms", "/System/Library/PrivateFrameworks/MobileTimer.framework/MobileTimer", "MTAlarm", "initWithHour:minute:", NO, "@32@0:8Q16Q24", "any"},
    /* Reminders (RemindersBridge.m) */
    {"reminders", "/System/Library/PrivateFrameworks/ReminderKit.framework/ReminderKit", "REMStore", "fetchListsForEventKitBridgingWithError:", NO, "@24@0:8^@16", "any"},
    {"reminders", "/System/Library/PrivateFrameworks/ReminderKit.framework/ReminderKit", "REMSaveRequest", "addReminderWithTitle:toListChangeItem:", NO, "@32@0:8@16@24", "any"},
    {"reminders", "/System/Library/PrivateFrameworks/ReminderKit.framework/ReminderKit", "REMSaveRequest", "saveSynchronouslyWithError:", NO, "B24@0:8^@16", "any"},
    /* Apps & Browser (AppsBridge.m, open_url.m) */
    {"apps", "/System/Library/Frameworks/CoreServices.framework/CoreServices", "LSApplicationWorkspace", "defaultWorkspace", YES, "@16@0:8", "any"},
    {"apps", "/System/Library/Frameworks/CoreServices.framework/CoreServices", "LSApplicationWorkspace", "applicationIsInstalled:", NO, "B24@0:8@16", "any"},
    {"apps", "/System/Library/Frameworks/CoreServices.framework/CoreServices", "LSApplicationWorkspace", "allInstalledApplications", NO, "@16@0:8", "any"},
    {"apps", "/System/Library/Frameworks/CoreServices.framework/CoreServices", "LSApplicationWorkspace", "installApplication:withOptions:error:", NO, "B40@0:8@16@24^@32", "any"},
    {"apps", "/System/Library/Frameworks/CoreServices.framework/CoreServices", "LSApplicationWorkspace", "uninstallApplication:withOptions:error:usingBlock:", NO, "B48@0:8@16@24^@32@?40", "any"},
    {"browser.open", "/System/Library/Frameworks/CoreServices.framework/CoreServices", "LSApplicationWorkspace", "openURL:withOptions:error:", NO, "B40@0:8@16@24^@32", "any"},
    {"apps", "/System/Library/Frameworks/CoreServices.framework/CoreServices", "LSApplicationProxy", "applicationProxyForIdentifier:", YES, "@24@0:8@16", "any"},
    {"apps.store", "/System/Library/PrivateFrameworks/StoreServices.framework/StoreServices", "SSLookupRequest", "startWithLookupBlock:", NO, "v24@0:8@?16", "any"},
    {"apps.store", "/System/Library/PrivateFrameworks/StoreServices.framework/StoreServices", "SSPurchase", "purchaseWithBuyParameters:", YES, "@24@0:8@16", "any"},
    {"apps.store", "/System/Library/PrivateFrameworks/StoreServices.framework/StoreServices", "SSPurchaseRequest", "initWithPurchases:", NO, "@24@0:8@16", "any"},
    /* Live Activities (ActivityBridge.m) */
    {"activities", "/System/Library/Frameworks/ActivityKit.framework/ActivityKit", "ACActivityCenter", "init", NO, "@16@0:8", "any"},
    {"activities", "/System/Library/Frameworks/ActivityKit.framework/ActivityKit", "ACActivityCenter", "observeDescriptorsWithHandler:", NO, "@24@0:8@?16", "any"},
    /* Siri language (LanguageSettings.m) */
    {"siri.language", "/System/Library/PrivateFrameworks/AssistantServices.framework/AssistantServices", "AFPreferences", "sharedPreferences", YES, "@16@0:8", "any"},
    {"siri.language", "/System/Library/PrivateFrameworks/AssistantServices.framework/AssistantServices", "AFPreferences", "languageCode", NO, "@16@0:8", "any"},
    {"siri.language", "/System/Library/PrivateFrameworks/AssistantServices.framework/AssistantServices", "AFPreferences", "setLanguageCode:", NO, "v24@0:8@16", "any"},
    {"siri.language", "/System/Library/PrivateFrameworks/AssistantServices.framework/AssistantServices", "AFPreferences", "synchronize", NO, "v16@0:8", "any"},
};

static NSDictionary *probe_protocol_method(const char *proto_name, const char *sel_name, const char *expected) {
    Protocol *proto = objc_getProtocol(proto_name);
    if (!proto) {
        return @{
            @"protocol": @(proto_name),
            @"selector": @(sel_name),
            @"expected_encoding": @(expected),
            @"actual_encoding": [NSNull null],
            @"status": @"missing_protocol",
        };
    }
    struct objc_method_description desc = protocol_getMethodDescription(proto, sel_registerName(sel_name), YES, YES);
    if (!desc.types) {
        desc = protocol_getMethodDescription(proto, sel_registerName(sel_name), NO, YES);
    }
    if (!desc.types) {
        return @{
            @"protocol": @(proto_name),
            @"selector": @(sel_name),
            @"expected_encoding": @(expected),
            @"actual_encoding": [NSNull null],
            @"status": @"missing_selector",
        };
    }
    BOOL matched = strcmp(desc.types, expected) == 0;
    return @{
        @"protocol": @(proto_name),
        @"selector": @(sel_name),
        @"expected_encoding": @(expected),
        @"actual_encoding": @(desc.types),
        @"status": matched ? @"matched" : @"encoding_mismatch",
    };
}

static NSDictionary *probe_symbol(const char *library, const char *symbol) {
    void *handle = dlopen(library, RTLD_LAZY | RTLD_LOCAL);
    if (!handle) {
        return @{@"library": @(library), @"symbol": @(symbol), @"status": @"missing_library"};
    }
    void *addr = dlsym(handle, symbol);
    return @{@"library": @(library), @"symbol": @(symbol), @"status": addr ? @"present" : @"missing_symbol"};
}

int main(void) {
    @autoreleasepool {
        NSDictionary *sysver = [NSDictionary dictionaryWithContentsOfFile:@"/System/Library/CoreServices/SystemVersion.plist"];
        char kernel_build[64] = {0};
        size_t kb_len = sizeof(kernel_build);
        sysctlbyname("kern.osversion", kernel_build, &kb_len, NULL, 0);

        char jbroot_buf[PATH_MAX] = {0};
        BOOL has_jbroot = icb_resolve_jbroot(jbroot_buf, sizeof(jbroot_buf));

        /* Also opportunistically load MediaExperience for newer iOS versions */
        dlopen("/System/Library/PrivateFrameworks/MediaExperience.framework/MediaExperience", RTLD_LAZY | RTLD_LOCAL);

        NSMutableArray *results = [NSMutableArray array];
        NSUInteger matched_count = 0;
        NSUInteger mismatch_count = 0;
        NSUInteger missing_count = 0;
        NSUInteger springboard_deferred = 0;

        size_t count = sizeof(kBaseline) / sizeof(kBaseline[0]);
        for (size_t i = 0; i < count; i++) {
            const ABIExpectation *item = &kBaseline[i];
            BOOL fw_loaded = YES;
            if (item->framework) {
                void *handle = dlopen(item->framework, RTLD_LAZY | RTLD_LOCAL);
                if (!handle) {
                    fw_loaded = NO;
                }
            }
            Class cls = objc_getClass(item->class_name);
            NSString *status = nil;
            id actual_encoding = [NSNull null];
            if (!cls) {
                if (strcmp(item->context, "SpringBoard") == 0) {
                    status = @"requires_springboard_context";
                    springboard_deferred++;
                } else {
                    status = fw_loaded ? @"missing_class" : @"missing_framework";
                    missing_count++;
                }
            } else {
                SEL sel = sel_registerName(item->selector);
                Method m = item->class_method ? class_getClassMethod(cls, sel) : class_getInstanceMethod(cls, sel);
                if (!m) {
                    status = @"missing_selector";
                    missing_count++;
                } else {
                    const char *enc = method_getTypeEncoding(m);
                    actual_encoding = enc ? @(enc) : [NSNull null];
                    if (enc && strcmp(enc, item->expected_encoding) == 0) {
                        status = @"matched";
                        matched_count++;
                    } else {
                        status = @"encoding_mismatch";
                        mismatch_count++;
                    }
                }
            }
            [results addObject:@{
                @"service": @(item->service),
                @"framework": item->framework ? @(item->framework) : [NSNull null],
                @"class": @(item->class_name),
                @"selector": @(item->selector),
                @"class_method": @(item->class_method),
                @"context": @(item->context),
                @"expected_encoding": @(item->expected_encoding),
                @"actual_encoding": actual_encoding,
                @"status": status,
            }];
        }

        NSArray *protocols = @[
            probe_protocol_method("ACActivityOutputXPCServer", "activityDescriptorContentStatesWithError:", "@24@0:8o^@16"),
            probe_protocol_method("ACActivityOutputXPCServer", "subscribeWithOptions:error:", "@32@0:8@16o^@24"),
        ];

        NSArray *symbols = @[
            probe_symbol("/usr/lib/libAccessibility.dylib", "_AXSVoiceOverTouchEnabled"),
            probe_symbol("/usr/lib/libAccessibility.dylib", "_AXSVoiceOverTouchSetEnabled"),
            probe_symbol("libroot.dylib", "libroot_get_jbroot_prefix"),
        ];

        NSDictionary *payload = @{
            @"schema": @"ios-control-bridge.abi-probe.v1",
            @"read_only": @YES,
            @"os_version": sysver[@"ProductVersion"] ?: @"unknown",
            @"os_build": sysver[@"ProductBuildVersion"] ?: @(kernel_build),
            @"kernel_build": @(kernel_build),
            @"uid": @(geteuid()),
            @"bootstrap_prefix": has_jbroot ? @(jbroot_buf) : [NSNull null],
            @"observed_at_unix": @([[NSDate date] timeIntervalSince1970]),
            @"summary": @{
                @"total": @(count),
                @"matched": @(matched_count),
                @"encoding_mismatch": @(mismatch_count),
                @"missing": @(missing_count),
                @"requires_springboard_context": @(springboard_deferred),
            },
            @"selectors": results,
            @"protocols": protocols,
            @"symbols": symbols,
        };

        NSData *json = [NSJSONSerialization dataWithJSONObject:payload options:0 error:NULL];
        if (!json) {
            fprintf(stdout, "{\"schema\":\"ios-control-bridge.abi-probe.v1\",\"error\":\"json_encode_failed\"}\n");
            return 4;
        }
        fwrite(json.bytes, 1, json.length, stdout);
        fputc('\n', stdout);
        fflush(stdout);
        return 0;
    }
}

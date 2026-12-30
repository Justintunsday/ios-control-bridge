#ifndef ICB_ROOTHIDE_PATHS_H
#define ICB_ROOTHIDE_PATHS_H

/*
 * Dynamic RootHide / Rootless bootstrap path resolver for C and Objective-C.
 *
 * Uses only POSIX/C/dyld APIs so it is safe to call from injected tweak
 * constructors and background threads (no Foundation objects or constant
 * NSStrings, preserving the arm64e SpringBoard shim safety invariant).
 *
 * Resolution order:
 *   1. ICB_BOOTSTRAP_ROOT environment override (if absolute path)
 *   2. Static compile-time prefix (ICB_STATIC_PREFIX, used only for Rootless)
 *   3. dlopen("libroot.dylib") -> libroot_get_jbroot_prefix()
 *   4. dladdr() image path / executable path ancestor `.jbroot-<hex>` or
 *      sibling `.jbroot` symlink
 *   5. Fallback `/var/jb` when present as a directory (Rootless)
 */

#include <ctype.h>
#include <dlfcn.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#ifndef ICB_STATIC_PREFIX
#define ICB_STATIC_PREFIX ""
#endif

typedef const char *(*icb_libroot_prefix_fn)(void);

static inline void icb_trim_trailing_slashes(char *path) {
    if (!path) return;
    size_t len = strlen(path);
    while (len > 1 && path[len - 1] == '/') {
        path[--len] = '\0';
    }
}

static inline bool icb_is_jbroot_segment(const char *seg, size_t len) {
    if (len <= 8 || strncmp(seg, ".jbroot-", 8) != 0) return false;
    for (size_t i = 8; i < len; i++) {
        if (!isxdigit((unsigned char)seg[i])) return false;
    }
    return true;
}

static inline bool icb_extract_jbroot_from_path(const char *path, char *out, size_t out_size) {
    if (!path || path[0] != '/') return false;
    char resolved[PATH_MAX];
    const char *scan = realpath(path, resolved) ? resolved : path;

    /* Walk segments looking for `.jbroot-<hex>` */
    const char *p = scan;
    while (*p) {
        while (*p == '/') p++;
        if (!*p) break;
        const char *end = strchr(p, '/');
        size_t seglen = end ? (size_t)(end - p) : strlen(p);
        if (icb_is_jbroot_segment(p, seglen)) {
            size_t prefix_len = (size_t)((p + seglen) - scan);
            if (prefix_len > 0 && prefix_len < out_size) {
                memcpy(out, scan, prefix_len);
                out[prefix_len] = '\0';
                icb_trim_trailing_slashes(out);
                return true;
            }
        }
        if (!end) break;
        p = end + 1;
    }

    /* Check sibling `.jbroot` symlink in the file's directory */
    char dir[PATH_MAX];
    snprintf(dir, sizeof(dir), "%s", scan);
    char *slash = strrchr(dir, '/');
    if (slash) {
        *slash = '\0';
        char marker[PATH_MAX];
        char target[PATH_MAX];
        int n = snprintf(marker, sizeof(marker), "%s/.jbroot", dir);
        if (n > 0 && (size_t)n < sizeof(marker) && realpath(marker, target) != NULL) {
            struct stat st;
            if (stat(target, &st) == 0 && S_ISDIR(st.st_mode)) {
                icb_trim_trailing_slashes(target);
                if (strlen(target) < out_size && strcmp(target, "/") != 0) {
                    snprintf(out, out_size, "%s", target);
                    return true;
                }
            }
        }
    }
    return false;
}

static inline bool icb_resolve_via_libroot(char *out, size_t out_size) {
    static const char *candidates[] = {
        "@loader_path/../../lib/libroot.dylib",
        "@loader_path/../lib/libroot.dylib",
        "@executable_path/../../lib/libroot.dylib",
        "@executable_path/../lib/libroot.dylib",
        "/usr/lib/libroot.dylib",
        "libroot.dylib",
    };
    for (size_t i = 0; i < sizeof(candidates) / sizeof(candidates[0]); i++) {
        void *handle = dlopen(candidates[i], RTLD_LAZY | RTLD_LOCAL);
        if (!handle) continue;
        icb_libroot_prefix_fn fn = (icb_libroot_prefix_fn)dlsym(handle, "libroot_get_jbroot_prefix");
        if (fn) {
            const char *prefix = fn();
            if (prefix && prefix[0] == '/' && strcmp(prefix, "/") != 0) {
                snprintf(out, out_size, "%s", prefix);
                icb_trim_trailing_slashes(out);
                dlclose(handle);
                return true;
            }
        }
        dlclose(handle);
    }
    return false;
}

static inline bool icb_resolve_jbroot(char *out, size_t out_size) {
    if (!out || out_size < 4) return false;

    const char *env_root = getenv("ICB_BOOTSTRAP_ROOT");
    if (env_root && env_root[0] == '/') {
        snprintf(out, out_size, "%s", env_root);
        icb_trim_trailing_slashes(out);
        return out[0] == '/' && strcmp(out, "/") != 0;
    }

    if (ICB_STATIC_PREFIX[0] == '/') {
        snprintf(out, out_size, "%s", ICB_STATIC_PREFIX);
        icb_trim_trailing_slashes(out);
        return true;
    }

    if (icb_resolve_via_libroot(out, out_size)) {
        return true;
    }

    /* Check our own loaded image path (works inside injected tweaks like SpringBoard) */
    Dl_info dli;
    if (dladdr((const void *)&icb_resolve_jbroot, &dli) != 0 && dli.dli_fname) {
        if (icb_extract_jbroot_from_path(dli.dli_fname, out, out_size)) {
            return true;
        }
    }

    /* Check active executable path */
    char exe_buf[PATH_MAX];
    uint32_t exe_size = (uint32_t)sizeof(exe_buf);
    if (_NSGetExecutablePath(exe_buf, &exe_size) == 0) {
        if (icb_extract_jbroot_from_path(exe_buf, out, out_size)) {
            return true;
        }
    }

    /* Rootless fallback */
    struct stat st;
    if (stat("/var/jb", &st) == 0 && S_ISDIR(st.st_mode)) {
        snprintf(out, out_size, "/var/jb");
        return true;
    }

    return false;
}

static inline bool icb_join_jbroot(char *out, size_t out_size, const char *suffix) {
    char root[PATH_MAX];
    if (!icb_resolve_jbroot(root, sizeof(root))) return false;
    const char *rel = (suffix && suffix[0] == '/') ? suffix : "";
    int n = (suffix && suffix[0] != '/')
        ? snprintf(out, out_size, "%s/%s", root, suffix)
        : snprintf(out, out_size, "%s%s", root, rel);
    return n > 0 && (size_t)n < out_size;
}

/*
 * Resolve the SpringBoard IPC runtime directory safely within Darwin's
 * 104-byte sockaddr_un.sun_path limit.
 */
static inline bool icb_resolve_spring_runtime_dir(char *out, size_t out_size) {
    if (!out || out_size < 16) return false;
    const char *override = getenv("ICB_ELLEKIT_DIR");
    if (override && override[0] == '/') {
        snprintf(out, out_size, "%s", override);
        icb_trim_trailing_slashes(out);
        return true;
    }
    char root[PATH_MAX];
    if (icb_resolve_jbroot(root, sizeof(root))) {
        if (strcmp(root, "/var/jb") == 0) {
            int n = snprintf(out, out_size, "/var/jb/var/run/ios-control-bridge");
            if (n > 0 && (size_t)n < out_size) return true;
        }
    }
    /* RootHide & default: short, mobile-owned directory safe from sun_path truncation */
    int n = snprintf(out, out_size, "/var/mobile/Library/ios-control-bridge");
    return n > 0 && (size_t)n < out_size;
}

#endif /* ICB_ROOTHIDE_PATHS_H */

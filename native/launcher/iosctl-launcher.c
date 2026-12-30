/*
 * Compiled Mach-O RootHide/Rootless launcher for `iosctl`.
 *
 * Under RootHide, XNU/launchd and non-vroot callers (e.g., personal-agent-ios
 * Swift Process invocations) cannot reliably resolve `#!/usr/bin/env python3`
 * virtual shebangs. This launcher dynamically resolves the active randomized
 * `.jbroot-<hex>` prefix via RootHidePaths.h, configures PATH / PYTHONPATH /
 * ICB_BOOTSTRAP_ROOT / SSL_CERT_FILE / TMPDIR, locates python3 inside the
 * bootstrap, and execv()s `python3 -m ios_control_bridge <args...>`.
 */
#include <errno.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "../common/RootHidePaths.h"

static bool join_path(char out[PATH_MAX], const char *prefix, const char *suffix) {
    int n = snprintf(out, PATH_MAX, "%s%s", prefix, suffix);
    return n > 0 && (size_t)n < PATH_MAX;
}

static void configure_env(const char *prefix) {
    if (prefix && prefix[0] == '/') {
        setenv("ICB_BOOTSTRAP_ROOT", prefix, 1);

        const char *current_path = getenv("PATH");
        char path_buf[PATH_MAX * 2];
        snprintf(
            path_buf,
            sizeof(path_buf),
            "%s/usr/local/bin:%s/usr/bin:%s/bin:%s/usr/sbin:%s/sbin%s%s",
            prefix, prefix, prefix, prefix, prefix,
            (current_path && current_path[0]) ? ":" : "",
            (current_path && current_path[0]) ? current_path : ""
        );
        setenv("PATH", path_buf, 1);

        char src_dir[PATH_MAX];
        if (join_path(src_dir, prefix, "/usr/lib/ios-control-bridge/src")) {
            const char *existing_py = getenv("PYTHONPATH");
            char py_buf[PATH_MAX * 2];
            if (existing_py && existing_py[0]) {
                snprintf(py_buf, sizeof(py_buf), "%s:%s", src_dir, existing_py);
            } else {
                snprintf(py_buf, sizeof(py_buf), "%s", src_dir);
            }
            setenv("PYTHONPATH", py_buf, 1);
        }

        char candidate[PATH_MAX];
        if (!getenv("SSL_CERT_FILE")) {
            const char *certs[] = {"/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt"};
            for (size_t i = 0; i < 2; i++) {
                if (join_path(candidate, prefix, certs[i]) && access(candidate, R_OK) == 0) {
                    setenv("SSL_CERT_FILE", candidate, 1);
                    break;
                }
            }
        }
        if (!getenv("TMPDIR") && join_path(candidate, prefix, "/tmp") && access(candidate, W_OK) == 0) {
            setenv("TMPDIR", candidate, 1);
        }
    }
    setenv("PYTHONDONTWRITEBYTECODE", "1", 1);
}

static bool resolve_python(const char *prefix, char out[PATH_MAX]) {
    const char *override = getenv("ICB_PYTHON");
    if (override && override[0] == '/' && access(override, X_OK) == 0) {
        snprintf(out, PATH_MAX, "%s", override);
        return true;
    }
    if (prefix && prefix[0] == '/') {
        const char *rel[] = {"/usr/bin/python3", "/usr/local/bin/python3", "/bin/python3"};
        for (size_t i = 0; i < 3; i++) {
            if (join_path(out, prefix, rel[i]) && access(out, X_OK) == 0) {
                return true;
            }
        }
    }
    const char *sys_candidates[] = {"/usr/bin/python3", "/usr/local/bin/python3"};
    for (size_t i = 0; i < 2; i++) {
        if (access(sys_candidates[i], X_OK) == 0) {
            snprintf(out, PATH_MAX, "%s", sys_candidates[i]);
            return true;
        }
    }
    return false;
}

int main(int argc, char **argv) {
    char prefix_buf[PATH_MAX] = {0};
    const char *prefix = icb_resolve_jbroot(prefix_buf, sizeof(prefix_buf)) ? prefix_buf : NULL;
    configure_env(prefix);

    char python_bin[PATH_MAX] = {0};
    if (!resolve_python(prefix, python_bin)) {
        fprintf(stderr, "iosctl: unable to locate python3 under bootstrap prefix '%s'\n",
                prefix ? prefix : "(none)");
        return 127;
    }

    char **args = calloc((size_t)argc + 4, sizeof(char *));
    if (!args) {
        return 126;
    }
    args[0] = python_bin;
    args[1] = "-m";
    args[2] = "ios_control_bridge";
    for (int i = 1; i < argc; i++) {
        args[i + 2] = argv[i];
    }
    args[argc + 2] = NULL;

    execv(python_bin, args);
    int err = errno;
    free(args);
    fprintf(stderr, "iosctl: execv(%s) failed: %s\n", python_bin, strerror(err));
    return err == ENOENT ? 127 : 126;
}

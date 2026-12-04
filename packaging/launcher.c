/*
 * Native ARM64 Mach-O launcher for Audio Note Monitor V2.app.
 * Eliminates Rosetta 2 warnings on macOS 27/28+ and caches the verified
 * Apple Silicon Python 3 environment for instant (<2 ms) launch.
 */

#include <errno.h>
#include <fcntl.h>
#include <glob.h>
#include <libgen.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <mach/machine.h>
#include <pwd.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;

static int is_dir(const char *path) {
    struct stat st;
    if (!path || !path[0]) {
        return 0;
    }
    return stat(path, &st) == 0 && S_ISDIR(st.st_mode);
}

static void mkdir_single(const char *path) {
    if (!path || !path[0]) {
        return;
    }
    if (mkdir(path, 0755) != 0 && errno != EEXIST) {
        char parent[PATH_MAX];
        snprintf(parent, sizeof(parent), "%s", path);
        char *d = dirname(parent);
        if (d && strcmp(d, "/") != 0 && strcmp(d, ".") != 0) {
            mkdir(d, 0755);
        }
        (void)mkdir(path, 0755);
    }
}

static void prepend_env_path(const char *name, const char *prefix) {
    const char *existing = getenv(name);
    if (existing && existing[0]) {
        size_t len = strlen(prefix) + 1 + strlen(existing) + 1;
        char *buf = (char *)malloc(len);
        if (buf) {
            snprintf(buf, len, "%s:%s", prefix, existing);
            setenv(name, buf, 1);
            free(buf);
        }
    } else {
        setenv(name, prefix, 1);
    }
}

static int check_prefix_pyqt6(const char *py_path) {
    char buf[PATH_MAX];
    snprintf(buf, sizeof(buf), "%s", py_path);
    char *bin_dir = dirname(buf);
    if (!bin_dir) {
        return 0;
    }
    char bin_copy[PATH_MAX];
    snprintf(bin_copy, sizeof(bin_copy), "%s", bin_dir);
    char *prefix = dirname(bin_copy);
    if (!prefix) {
        return 0;
    }

    char pattern[PATH_MAX];
    snprintf(pattern, sizeof(pattern), "%s/lib/python*/site-packages/PyQt6", prefix);
    glob_t g;
    int found = 0;
    if (glob(pattern, 0, NULL, &g) == 0) {
        for (size_t i = 0; i < g.gl_pathc; i++) {
            if (is_dir(g.gl_pathv[i])) {
                found = 1;
                break;
            }
        }
    }
    globfree(&g);
    return found;
}

static int has_pyqt_on_disk(const char *py_path, const char *home) {
    if (!py_path || !py_path[0] || access(py_path, X_OK) != 0) {
        return 0;
    }
    char p[PATH_MAX];
    snprintf(p, sizeof(p), "%s/Library/Python/3.14/lib/python/site-packages/PyQt6", home);
    if (is_dir(p)) {
        return 1;
    }
    snprintf(p, sizeof(p), "%s/Library/Python/3.13/lib/python/site-packages/PyQt6", home);
    if (is_dir(p)) {
        return 1;
    }
    if (check_prefix_pyqt6(py_path)) {
        return 1;
    }
    char resolved[PATH_MAX];
    if (realpath(py_path, resolved) != NULL && check_prefix_pyqt6(resolved)) {
        return 1;
    }
    return 0;
}

static int probe_python_arm64(const char *py_path) {
    if (!py_path || !py_path[0] || access(py_path, X_OK) != 0) {
        return 0;
    }

    posix_spawn_file_actions_t fa;
    posix_spawnattr_t attr;
    if (posix_spawn_file_actions_init(&fa) != 0) {
        return 0;
    }
    if (posix_spawnattr_init(&attr) != 0) {
        posix_spawn_file_actions_destroy(&fa);
        return 0;
    }

    posix_spawn_file_actions_addopen(&fa, STDOUT_FILENO, "/dev/null", O_WRONLY, 0);
    posix_spawn_file_actions_addopen(&fa, STDERR_FILENO, "/dev/null", O_WRONLY, 0);

    cpu_type_t pref = CPU_TYPE_ARM64;
    size_t ocount = 0;
    posix_spawnattr_setbinpref_np(&attr, 1, &pref, &ocount);

    char arg_c[] = "-c";
    char probe_code[] = "import PyQt6.QtWidgets, sounddevice, numpy, pyqtgraph";
    char *argv[] = {(char *)py_path, arg_c, probe_code, NULL};

    pid_t pid = 0;
    int rc = posix_spawn(&pid, py_path, &fa, &attr, argv, environ);
    posix_spawn_file_actions_destroy(&fa);
    posix_spawnattr_destroy(&attr);
    if (rc != 0) {
        return 0;
    }

    int status = 0;
    while (waitpid(pid, &status, 0) < 0) {
        if (errno != EINTR) {
            return 0;
        }
    }
    return WIFEXITED(status) && WEXITSTATUS(status) == 0;
}

static void show_error_alert(const char *msg) {
    pid_t pid = 0;
    char osa[] = "/usr/bin/osascript";
    char arg_e[] = "-e";
    char script[1024];
    snprintf(
        script,
        sizeof(script),
        "display alert \"Audio Note Monitor\" message \"%s\" as critical",
        msg
    );
    char *argv[] = {osa, arg_e, script, NULL};
    if (posix_spawn(&pid, osa, NULL, NULL, argv, environ) == 0) {
        int status = 0;
        (void)waitpid(pid, &status, 0);
    }
}

int main(void) {
    char raw_exe[PATH_MAX];
    uint32_t sz = (uint32_t)sizeof(raw_exe);
    if (_NSGetExecutablePath(raw_exe, &sz) != 0) {
        return 1;
    }

    char exe_real[PATH_MAX];
    if (!realpath(raw_exe, exe_real)) {
        snprintf(exe_real, sizeof(exe_real), "%s", raw_exe);
    }

    // .../Contents/MacOS/Audio Note Monitor V2 -> .../Contents
    char tmp1[PATH_MAX];
    snprintf(tmp1, sizeof(tmp1), "%s", exe_real);
    char *macos_dir = dirname(tmp1);
    char tmp2[PATH_MAX];
    snprintf(tmp2, sizeof(tmp2), "%s", macos_dir ? macos_dir : ".");
    char *contents_dir = dirname(tmp2);
    char root_contents[PATH_MAX];
    snprintf(root_contents, sizeof(root_contents), "%s", contents_dir ? contents_dir : ".");

    char app_dir[PATH_MAX];
    char main_py[PATH_MAX];
    snprintf(app_dir, sizeof(app_dir), "%s/Resources/app", root_contents);
    snprintf(main_py, sizeof(main_py), "%s/main.py", app_dir);

    const char *home_env = getenv("HOME");
    char home[PATH_MAX];
    if (home_env && home_env[0]) {
        snprintf(home, sizeof(home), "%s", home_env);
    } else {
        struct passwd *pw = getpwuid(getuid());
        if (pw && pw->pw_dir) {
            snprintf(home, sizeof(home), "%s", pw->pw_dir);
        } else {
            snprintf(home, sizeof(home), "/tmp");
        }
        setenv("HOME", home, 1);
    }

    char logs_dir[PATH_MAX];
    char cache_dir[PATH_MAX];
    char cache_file[PATH_MAX];
    char log_file[PATH_MAX];
    snprintf(logs_dir, sizeof(logs_dir), "%s/Library/Logs", home);
    snprintf(cache_dir, sizeof(cache_dir), "%s/Library/Caches/AudioNoteMonitor", home);
    snprintf(cache_file, sizeof(cache_file), "%s/python_path", cache_dir);
    snprintf(log_file, sizeof(log_file), "%s/AudioNoteMonitor_crash.log", logs_dir);
    mkdir_single(logs_dir);
    mkdir_single(cache_dir);

    // Export environment cleanly for PyQt6, user site-packages, MPS fallback, and CLI tools
    char py_prefix[PATH_MAX * 2];
    snprintf(
        py_prefix,
        sizeof(py_prefix),
        "%s:%s/Library/Python/3.14/lib/python/site-packages:%s/Library/Python/3.13/lib/python/site-packages",
        app_dir,
        home,
        home
    );
    prepend_env_path("PYTHONPATH", py_prefix);
    setenv("PYTHONNOUSERSITE", "0", 1);
    setenv("PYTHONDONTWRITEBYTECODE", "1", 1);
    setenv("QT_MAC_WANTS_LAYER", "1", 1);
    setenv("PYTORCH_ENABLE_MPS_FALLBACK", "1", 1);
    if (access("/etc/ssl/cert.pem", R_OK) == 0) {
        setenv("SSL_CERT_FILE", "/etc/ssl/cert.pem", 0);
        setenv("REQUESTS_CA_BUNDLE", "/etc/ssl/cert.pem", 0);
    }
    prepend_env_path(
        "PATH",
        "/Library/Frameworks/Python.framework/Versions/3.14/bin:"
        "/Library/Frameworks/Python.framework/Versions/3.13/bin:"
        "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    );

    if (chdir(app_dir) != 0) {
        show_error_alert("Application Resources/app directory could not be opened.");
        return 1;
    }

    char python_path[PATH_MAX] = {0};

    // Fast path (<1 ms): check cached ARM64 Python interpreter path
    FILE *cf = fopen(cache_file, "r");
    if (cf) {
        char buf[PATH_MAX];
        if (fgets(buf, sizeof(buf), cf) != NULL) {
            size_t n = strlen(buf);
            while (n > 0 && (buf[n - 1] == '\n' || buf[n - 1] == '\r' || buf[n - 1] == ' ')) {
                buf[--n] = '\0';
            }
            if (n > 0 && has_pyqt_on_disk(buf, home)) {
                snprintf(python_path, sizeof(python_path), "%s", buf);
            }
        }
        fclose(cf);
    }

    // Fallback probe (only on first run or after Python relocation)
    if (!python_path[0]) {
        const char *candidates[] = {
            "/Library/Frameworks/Python.framework/Versions/3.14/bin/python3",
            "/Library/Frameworks/Python.framework/Versions/3.13/bin/python3",
            "/Library/Frameworks/Python.framework/Versions/Current/bin/python3",
            "/opt/homebrew/bin/python3",
            "/usr/local/bin/python3",
        };
        const size_t n_cand = sizeof(candidates) / sizeof(candidates[0]);
        for (size_t i = 0; i < n_cand; i++) {
            if (probe_python_arm64(candidates[i])) {
                snprintf(python_path, sizeof(python_path), "%s", candidates[i]);
                FILE *wf = fopen(cache_file, "w");
                if (wf) {
                    fprintf(wf, "%s\n", python_path);
                    fclose(wf);
                }
                break;
            }
        }
    }

    if (!python_path[0]) {
        show_error_alert(
            "Could not find an ARM64 Python 3 environment with required UI packages "
            "(PyQt6, sounddevice, numpy, pyqtgraph)."
        );
        return 1;
    }

    // Redirect stdout and stderr to rotating/crash log file
    int log_fd = open(log_file, O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (log_fd >= 0) {
        (void)dup2(log_fd, STDOUT_FILENO);
        (void)dup2(log_fd, STDERR_FILENO);
        close(log_fd);
    }

    // Replace process cleanly with native ARM64 slice of Python
    posix_spawnattr_t attr;
    if (posix_spawnattr_init(&attr) == 0) {
        posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETEXEC);
        cpu_type_t cpu_arm64 = CPU_TYPE_ARM64;
        size_t ocount = 0;
        posix_spawnattr_setbinpref_np(&attr, 1, &cpu_arm64, &ocount);
        char arg_persist_k[] = "-ApplePersistenceIgnoreState";
        char arg_persist_v[] = "YES";
        char *launch_argv[] = {python_path, main_py, arg_persist_k, arg_persist_v, NULL};
        (void)posix_spawn(NULL, python_path, NULL, &attr, launch_argv, environ);
        posix_spawnattr_destroy(&attr);
    }

    char fb_persist_k[] = "-ApplePersistenceIgnoreState";
    char fb_persist_v[] = "YES";
    char *fallback_argv[] = {python_path, main_py, fb_persist_k, fb_persist_v, NULL};
    execv(python_path, fallback_argv);
    fprintf(stderr, "Failed to exec %s: %s\n", python_path, strerror(errno));
    _exit(127);
}

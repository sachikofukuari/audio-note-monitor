/*
 * Native Win64 Zero-Console GUI Launcher for Audio Note Monitor
 *
 * Launches the bundled offline PSF-signed runtime\pythonw.exe directly with
 * zero PowerShell / zero runtime downloads / zero hidden bootstrap scripts.
 *
 * Cross-compile on macOS with MinGW-w64:
 *   x86_64-w64-mingw32-windres windows/launcher_win.rc -O coff -o /tmp/launcher_win.res
 *   x86_64-w64-mingw32-gcc -O2 -Wall -Wextra -municode -mwindows -static-libgcc \
 *     -o "windows/Audio Note Monitor.exe" windows/launcher_win.c /tmp/launcher_win.res
 */

#ifndef __USE_MINGW_ANSI_STDIO
#define __USE_MINGW_ANSI_STDIO 1
#endif
#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#include <windows.h>
#include <wchar.h>

static BOOL file_exists(const wchar_t *path) {
    DWORD attr = GetFileAttributesW(path);
    return (attr != INVALID_FILE_ATTRIBUTES) && !(attr & FILE_ATTRIBUTE_DIRECTORY);
}

int WINAPI wWinMain(HINSTANCE hInstance, HINSTANCE hPrevInstance, PWSTR lpCmdLine, int nCmdShow) {
    (void)hInstance;
    (void)hPrevInstance;
    (void)nCmdShow;

    wchar_t exe_path[MAX_PATH];
    if (!GetModuleFileNameW(NULL, exe_path, MAX_PATH)) {
        return 1;
    }

    wchar_t exe_dir[MAX_PATH];
    wcsncpy(exe_dir, exe_path, MAX_PATH - 1);
    exe_dir[MAX_PATH - 1] = L'\0';
    wchar_t *slash = wcsrchr(exe_dir, L'\\');
    if (slash) {
        *slash = L'\0';
    }

    /* Locate app root directory (either alongside this .exe or one level up) */
    wchar_t root_dir[MAX_PATH];
    wchar_t probe[MAX_PATH];
    if (swprintf(probe, MAX_PATH, L"%ls\\main.py", exe_dir) < 0) {
        return 1;
    }
    if (file_exists(probe)) {
        wcsncpy(root_dir, exe_dir, MAX_PATH - 1);
        root_dir[MAX_PATH - 1] = L'\0';
    } else {
        wcsncpy(root_dir, exe_dir, MAX_PATH - 1);
        root_dir[MAX_PATH - 1] = L'\0';
        wchar_t *up = wcsrchr(root_dir, L'\\');
        if (up) {
            *up = L'\0';
        }
        if (swprintf(probe, MAX_PATH, L"%ls\\main.py", root_dir) < 0 || !file_exists(probe)) {
            wcsncpy(root_dir, exe_dir, MAX_PATH - 1);
            root_dir[MAX_PATH - 1] = L'\0';
        }
    }

    /* Prefer AudioNoteMonitor.pyw (sets Per-Monitor DPI + AppUserModelID), fallback to main.py */
    wchar_t entry_py[MAX_PATH];
    if (swprintf(entry_py, MAX_PATH, L"%ls\\windows\\AudioNoteMonitor.pyw", root_dir) < 0) {
        return 1;
    }
    if (!file_exists(entry_py)) {
        if (swprintf(entry_py, MAX_PATH, L"%ls\\main.py", root_dir) < 0) {
            return 1;
        }
    }

    if (!file_exists(entry_py)) {
        MessageBoxW(
            NULL,
            L"Could not locate Audio Note Monitor application files (main.py).\n\n"
            L"Please re-extract the complete Audio-Note-Monitor-Windows-Portable ZIP or reinstall via Setup.",
            L"Audio Note Monitor",
            MB_ICONERROR | MB_OK
        );
        return 1;
    }

    /* Search self-contained runtime\pythonw.exe first, then .venv\Scripts\pythonw.exe */
    wchar_t bundled_pyw[MAX_PATH];
    wchar_t venv_pyw[MAX_PATH];
    wchar_t selected_pyw[MAX_PATH];
    if (swprintf(bundled_pyw, MAX_PATH, L"%ls\\runtime\\pythonw.exe", root_dir) < 0 ||
        swprintf(venv_pyw, MAX_PATH, L"%ls\\.venv\\Scripts\\pythonw.exe", root_dir) < 0) {
        return 1;
    }

    if (file_exists(bundled_pyw)) {
        wcsncpy(selected_pyw, bundled_pyw, MAX_PATH - 1);
        selected_pyw[MAX_PATH - 1] = L'\0';
    } else if (file_exists(venv_pyw)) {
        wcsncpy(selected_pyw, venv_pyw, MAX_PATH - 1);
        selected_pyw[MAX_PATH - 1] = L'\0';
    } else {
        MessageBoxW(
            NULL,
            L"Bundled Python runtime (runtime\\pythonw.exe) was not found.\n\n"
            L"If antivirus quarantined a file or the ZIP was only partially extracted, "
            L"re-extract Audio-Note-Monitor-Windows-Portable.zip completely or reinstall via Setup.",
            L"Audio Note Monitor",
            MB_ICONERROR | MB_OK
        );
        return 1;
    }

    const wchar_t *extra_args = (lpCmdLine != NULL) ? lpCmdLine : L"";
    while (*extra_args == L' ' || *extra_args == L'\t') {
        extra_args++;
    }
    if (wcslen(extra_args) > 2048) {
        MessageBoxW(
            NULL,
            L"Launch arguments exceed the maximum supported length.",
            L"Audio Note Monitor",
            MB_ICONERROR | MB_OK
        );
        return 1;
    }

    wchar_t cmd[4096];
    int n_fmt = (*extra_args != L'\0')
        ? swprintf(cmd, 4096, L"\"%ls\" \"%ls\" %ls", selected_pyw, entry_py, extra_args)
        : swprintf(cmd, 4096, L"\"%ls\" \"%ls\"", selected_pyw, entry_py);
    if (n_fmt < 0 || n_fmt >= 4096) {
        return 1;
    }

    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof(si));
    si.cb = sizeof(si);
    ZeroMemory(&pi, sizeof(pi));

    if (!CreateProcessW(
            selected_pyw,
            cmd,
            NULL,
            NULL,
            FALSE,
            CREATE_NO_WINDOW,
            NULL,
            root_dir,
            &si,
            &pi)) {
        MessageBoxW(
            NULL,
            L"Could not start bundled runtime\\pythonw.exe.\n\n"
            L"Check Windows Security / Protection History or reinstall Audio Note Monitor.",
            L"Audio Note Monitor",
            MB_ICONERROR | MB_OK
        );
        return 1;
    }

    /* Catch immediate runtime startup failures instead of exiting silently */
    DWORD wait_rc = WaitForSingleObject(pi.hProcess, 1500);
    if (wait_rc == WAIT_OBJECT_0) {
        DWORD exit_code = 0;
        if (GetExitCodeProcess(pi.hProcess, &exit_code) && exit_code != 0) {
            wchar_t err_msg[1024];
            swprintf(
                err_msg,
                1024,
                L"Audio Note Monitor exited immediately (code %lu).\n\n"
                L"Check logs at:\n%%APPDATA%%\\AudioNoteMonitor\\crash.log\n%%APPDATA%%\\AudioNoteMonitor\\app.log",
                (unsigned long)exit_code
            );
            MessageBoxW(NULL, err_msg, L"Audio Note Monitor", MB_ICONERROR | MB_OK);
            CloseHandle(pi.hProcess);
            CloseHandle(pi.hThread);
            return (int)exit_code;
        }
    }

    CloseHandle(pi.hProcess);
    CloseHandle(pi.hThread);
    return 0;
}

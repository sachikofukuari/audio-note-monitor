; Audio Note Monitor — Self-Contained Offline NSIS Installer
; Compile cleanly on macOS or Windows:
;   makensis -V3 windows/installer.nsi
; Produces:
;   dist/Audio-Note-Monitor-Windows-Setup.exe

Unicode True
SetCompressor zlib
!include "MUI2.nsh"

!define APP_NAME "Audio Note Monitor"
!define APP_PUBLISHER "AudioNoteMonitor"
!define APP_VERSION "1.1.2"
!define UNINSTALL_REG_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\AudioNoteMonitor"

Name "${APP_NAME}"
OutFile "../dist/Audio-Note-Monitor-Windows-Setup.exe"
InstallDir "$LOCALAPPDATA\${APP_NAME}"
InstallDirRegKey HKCU "${UNINSTALL_REG_KEY}" "InstallLocation"
RequestExecutionLevel user
ShowInstDetails show
ShowUninstDetails show

; Modern UI appearance & finish action (points directly to PSF-signed runtime\pythonw.exe)
!define MUI_ICON "AppIcon.ico"
!define MUI_UNICON "AppIcon.ico"
!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_FUNCTION LaunchApp
!define MUI_FINISHPAGE_RUN_TEXT "Launch ${APP_NAME}"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "English"

Function LaunchApp
    SetOutPath "$INSTDIR"
    Exec '"$INSTDIR\runtime\pythonw.exe" "$INSTDIR\windows\AudioNoteMonitor.pyw"'
FunctionEnd

VIProductVersion "1.1.2.0"
VIAddVersionKey "ProductName" "${APP_NAME}"
VIAddVersionKey "CompanyName" "${APP_PUBLISHER}"
VIAddVersionKey "LegalCopyright" "© sachikofukuari"
VIAddVersionKey "FileDescription" "${APP_NAME} Self-Contained Offline Installer"
VIAddVersionKey "FileVersion" "${APP_VERSION}"
VIAddVersionKey "ProductVersion" "${APP_VERSION}"

Section "Install" SecMain
    SetOutPath "$INSTDIR"

    ; Pack complete self-contained offline Windows distribution folder
    File /r "../dist/Audio-Note-Monitor-Windows/*"

    ; Write uninstaller
    WriteUninstaller "$INSTDIR\Uninstall.exe"

    ; Start Menu & Desktop Shortcuts (target PSF-signed runtime\pythonw.exe directly)
    CreateDirectory "$SMPROGRAMS\${APP_NAME}"
    CreateShortcut "$SMPROGRAMS\${APP_NAME}\${APP_NAME}.lnk" "$INSTDIR\runtime\pythonw.exe" '"$INSTDIR\windows\AudioNoteMonitor.pyw"' "$INSTDIR\windows\AppIcon.ico" 0
    CreateShortcut "$SMPROGRAMS\${APP_NAME}\Uninstall.lnk" "$INSTDIR\Uninstall.exe" "" "$INSTDIR\windows\AppIcon.ico" 0
    CreateShortcut "$DESKTOP\${APP_NAME}.lnk" "$INSTDIR\runtime\pythonw.exe" '"$INSTDIR\windows\AudioNoteMonitor.pyw"' "$INSTDIR\windows\AppIcon.ico" 0

    ; Add/Remove Programs (Settings -> Installed Apps)
    WriteRegStr HKCU "${UNINSTALL_REG_KEY}" "DisplayName" "${APP_NAME}"
    WriteRegStr HKCU "${UNINSTALL_REG_KEY}" "DisplayVersion" "${APP_VERSION}"
    WriteRegStr HKCU "${UNINSTALL_REG_KEY}" "Publisher" "${APP_PUBLISHER}"
    WriteRegStr HKCU "${UNINSTALL_REG_KEY}" "DisplayIcon" "$INSTDIR\windows\AppIcon.ico"
    WriteRegStr HKCU "${UNINSTALL_REG_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
    WriteRegStr HKCU "${UNINSTALL_REG_KEY}" "InstallLocation" "$INSTDIR"
    WriteRegDWORD HKCU "${UNINSTALL_REG_KEY}" "NoModify" 1
    WriteRegDWORD HKCU "${UNINSTALL_REG_KEY}" "NoRepair" 1

    SectionGetSize ${SecMain} $0
    WriteRegDWORD HKCU "${UNINSTALL_REG_KEY}" "EstimatedSize" $0
SectionEnd

Section "Uninstall"
    Delete "$DESKTOP\${APP_NAME}.lnk"
    Delete "$SMPROGRAMS\${APP_NAME}\${APP_NAME}.lnk"
    Delete "$SMPROGRAMS\${APP_NAME}\Uninstall.lnk"
    RMDir "$SMPROGRAMS\${APP_NAME}"
    DeleteRegKey HKCU "${UNINSTALL_REG_KEY}"
    RMDir /r "$INSTDIR"
SectionEnd

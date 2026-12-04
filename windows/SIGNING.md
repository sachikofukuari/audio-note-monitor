# Windows Authenticode Code Signing & Microsoft Defender SmartScreen Guide

A self-signed certificate is **not** trusted by other users' Windows PCs and will still trigger SmartScreen warnings. To eliminate SmartScreen and third-party AV false positives for end users, sign both executables (`windows/Audio Note Monitor.exe` and `dist/Audio-Note-Monitor-Windows-Setup.exe`) with a **publicly trusted** Authenticode certificate.

---

## Option A (Recommended): Microsoft Trusted Signing (~$9.99/mo, Immediate SmartScreen Reputation)

1. In the **Azure Portal**, create an **Artifact Signing** (formerly Microsoft Trusted Signing) account, complete Identity Validation, and create a **Certificate Profile** (`Public Trust`).
2. Assign your user or CI service principal the **Artifact Signing Certificate Profile Signer** role on that profile.
3. On Windows (or a Windows CI runner), install:
   - **Windows 10/11 SDK** (`signtool.exe`)
   - **Azure CLI** (`az login`) or set `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_CLIENT_SECRET`
   - NuGet package `Microsoft.Trusted.Signing.Client` (contains `Azure.CodeSigning.Dlib.dll`)
4. Create `trusted_signing.json`:
   ```json
   {
     "Endpoint": "https://eus.codesigning.azure.net/",
     "CodeSigningAccountName": "<your-account-name>",
     "CertificateProfileName": "<your-profile-name>"
   }
   ```
5. Sign & verify the launcher, then rebuild `Setup.exe` and sign it too:
   ```powershell
   .\windows\sign_windows.ps1 -MetadataJson .\trusted_signing.json
   ```

---

## Option B: Standard OV/EV `.pfx` Code-Signing Certificate (macOS or Windows)

### On macOS (`osslsigncode` + `packaging/build_windows_exe.sh`):
Install `osslsigncode` (`brew install osslsigncode`), then build + sign in one step:
```bash
export ANM2_CODESIGN_PFX="/path/to/codesign.pfx"
export ANM2_CODESIGN_PASS="your-pfx-password"
bash packaging/build_windows_exe.sh
```
`build_windows_exe.sh` automatically signs `windows/Audio Note Monitor.exe` **before** packing the portable ZIP / NSIS installer, and signs `dist/Audio-Note-Monitor-Windows-Setup.exe` cleanly afterward with a SHA-256 RFC 3161 timestamp.

### On Windows (`SignTool.exe`):
```powershell
.\windows\sign_windows.ps1 -PfxPath C:\path\to\codesign.pfx -PfxPassword "your-pfx-password"
```

; Builds S15-Consult-Setup.exe: installs the dashboard app and the register
; scanner into C:\s15-consult with Desktop and Start-menu shortcuts.
; Build (after PyInstaller has made both .exe files in dist\):  makensis installer.nsi
Unicode true
!ifndef VERSION
  !define VERSION "1.0.0"  ; the GitHub build passes the release version
!endif
Name "S15 Consult ${VERSION}"
VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "S15 Consult"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "FileDescription" "S15 Consult installer"
OutFile "dist\S15-Consult-Setup.exe"
InstallDir "C:\s15-consult"
RequestExecutionLevel user
SetCompressor /SOLID lzma

Page directory
Page instfiles
UninstPage uninstConfirm
UninstPage instfiles

Section "Install"
  SetOutPath "$INSTDIR"
  File "dist\S15 Consult.exe"
  File "dist\S15 Register Scan.exe"
  CreateDirectory "$INSTDIR\logs"
  WriteUninstaller "$INSTDIR\Uninstall.exe"

  CreateShortcut "$DESKTOP\S15 Consult.lnk" "$INSTDIR\S15 Consult.exe"
  CreateDirectory "$SMPROGRAMS\S15 Consult"
  CreateShortcut "$SMPROGRAMS\S15 Consult\S15 Consult.lnk" "$INSTDIR\S15 Consult.exe"
  CreateShortcut "$SMPROGRAMS\S15 Consult\S15 Register Scan.lnk" "$INSTDIR\S15 Register Scan.exe"
  CreateShortcut "$SMPROGRAMS\S15 Consult\Logs folder.lnk" "$INSTDIR\logs"
  CreateShortcut "$SMPROGRAMS\S15 Consult\Uninstall.lnk" "$INSTDIR\Uninstall.exe"

  ; Listed in Settings > Apps so it can be removed normally.
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\S15Consult" "DisplayName" "S15 Consult"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\S15Consult" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\S15Consult" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\S15Consult" "DisplayVersion" "${VERSION}"
SectionEnd

Section "Uninstall"
  ; Keeps the logs folder, so diagnostics history survives a reinstall.
  Delete "$INSTDIR\S15 Consult.exe"
  Delete "$INSTDIR\S15 Register Scan.exe"
  Delete "$INSTDIR\Uninstall.exe"
  Delete "$DESKTOP\S15 Consult.lnk"
  RMDir /r "$SMPROGRAMS\S15 Consult"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\S15Consult"
SectionEnd

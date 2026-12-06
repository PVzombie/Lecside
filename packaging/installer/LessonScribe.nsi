# coding: utf-8
Unicode true
RequestExecutionLevel user

!ifndef BUILD_CONFIG
  !error "Build with Build-Installer.ps1, which supplies BUILD_CONFIG."
!endif
!include "${BUILD_CONFIG}"
!include MUI2.nsh
!include x64.nsh
!include WinVer.nsh

!define PRODUCT_NAME "Lecside · 课畔"
!define SHORTCUT_NAME "Lecside · 课畔"
!define LEGACY_NAME "随堂听写"
!define PRODUCT_VERSION "0.8.5"
!define APP_EXE "LessonScribe.exe"
!define ARP_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\LessonScribe"
!define INSTALL_MARKER "LessonScribe-install-52d9e7b2-899d-4621-9d09-1f0aefc88758"

Var LegacyOwnedInstall
!ifndef TEST_BUILD
Var DesktopShortcut
Var StartGroup
Var LegacyDesktopShortcut
Var LegacyStartGroup
!endif

Name "${PRODUCT_NAME} ${PRODUCT_VERSION}"
Caption "${PRODUCT_NAME} ${PRODUCT_VERSION} 安装程序"
OutFile "${OUTPUT_EXE}"
InstallDir "$LOCALAPPDATA\Programs\Lecside"
SetCompressor /SOLID zlib
SetDatablockOptimize on
SetOverwrite on
ShowInstDetails show
ShowUninstDetails show
BrandingText "${PRODUCT_NAME}"
VIProductVersion "0.8.5.0"

!define MUI_ABORTWARNING
!define MUI_ICON "${APP_ICON}"
!define MUI_UNICON "${APP_ICON}"
!define MUI_WELCOMEPAGE_TITLE "安装${PRODUCT_NAME}"
!define MUI_WELCOMEPAGE_TEXT "本程序内置英文识别模型 small.en，无需额外安装 Python。安装完成即可独立使用。$\r$\n$\r$\n如果已经运行${PRODUCT_NAME}，请先关闭软件再继续安装或更新。"
!define MUI_FINISHPAGE_TITLE "安装完成"
!define MUI_FINISHPAGE_TEXT "${PRODUCT_NAME} 已安装。可从桌面、开始菜单或安装目录中的快捷方式启动。首次使用会引导选择录音和英文识别设置。"
!ifndef TEST_BUILD
  !define MUI_FINISHPAGE_RUN "$INSTDIR\${APP_EXE}"
  !define MUI_FINISHPAGE_RUN_TEXT "启动${PRODUCT_NAME}"
!endif
!define MUI_UNCONFIRMPAGE_TEXT_TOP "将卸载${PRODUCT_NAME} 程序，个人设置、录音和课堂文本保留。请先关闭${PRODUCT_NAME}。"

!insertmacro MUI_PAGE_WELCOME
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE ValidateInstallTarget
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_UNPAGE_FINISH
!insertmacro MUI_LANGUAGE "SimpChinese"

VIAddVersionKey /LANG=${LANG_SIMPCHINESE} "ProductName" "${PRODUCT_NAME}"
VIAddVersionKey /LANG=${LANG_SIMPCHINESE} "ProductVersion" "${PRODUCT_VERSION}"
VIAddVersionKey /LANG=${LANG_SIMPCHINESE} "FileDescription" "${PRODUCT_NAME} 安装程序"
VIAddVersionKey /LANG=${LANG_SIMPCHINESE} "FileVersion" "${PRODUCT_VERSION}"
VIAddVersionKey /LANG=${LANG_SIMPCHINESE} "CompanyName" "${PRODUCT_NAME}"
VIAddVersionKey /LANG=${LANG_SIMPCHINESE} "LegalCopyright" "${PRODUCT_NAME}"

!ifdef RELEASE_REVISION_2
  !include "Prerequisite-r2.nsh"
!endif

Function .onInit
  SetShellVarContext current
  SetRegView 64
  ${IfNot} ${RunningX64}
    MessageBox MB_ICONSTOP "本安装包需要 64 位 Windows 10 或 Windows 11。" /SD IDOK
    SetErrorLevel 1
    Abort
  ${EndIf}
  ${IfNot} ${AtLeastWin10}
    MessageBox MB_ICONSTOP "本安装包需要 Windows 10 或 Windows 11。" /SD IDOK
    SetErrorLevel 1
    Abort
  ${EndIf}
  !ifdef RELEASE_REVISION_2
    Call RequireVCRuntime
  !endif
  !ifndef TEST_BUILD
    ; Prefer the existing installation path, unless /D supplied another path.
    StrCmp $INSTDIR "$LOCALAPPDATA\Programs\Lecside" 0 init_done
    ReadRegStr $0 HKCU "${ARP_KEY}" "InstallLocation"
    StrCmp $0 "" find_legacy_default
    StrCpy $INSTDIR $0
    Goto init_done
  find_legacy_default:
    ; Even if ARP registration was lost, a matching old marker can identify
    ; the legacy default directory. Never assume an unrelated folder is ours.
    ClearErrors
    FileOpen $0 "$LOCALAPPDATA\Programs\${LEGACY_NAME}\.lessonscribe-install" r
    IfErrors init_done
    FileRead $0 $1
    FileClose $0
    StrCmp $1 "${INSTALL_MARKER}" 0 init_done
    StrCpy $INSTDIR "$LOCALAPPDATA\Programs\${LEGACY_NAME}"
  init_done:
  !endif
FunctionEnd

; Do not overwrite or traverse unexpected reparse directories. Missing paths
; are permitted because clean installations have no directories yet.
Function CheckInstallDirectory
  Exch $0
  Push $1
  System::Call 'kernel32::GetFileAttributesW(w r0) i.r1'
  StrCmp $1 -1 dir_ok
  IntOp $1 $1 & 0x400
  IntCmp $1 0 dir_ok
  MessageBox MB_ICONSTOP "安装目录包含链接或重解析点。请选择一个普通的安装目录。" /SD IDOK
  SetErrorLevel 1
  Abort
  dir_ok:
  Pop $1
  Pop $0
FunctionEnd

; A registered Start Menu folder must not be a junction/symlink. Never
; traverse it to migrate or remove shortcuts. A missing folder is safe.
!macro DefineIsShortcutGroupSafe FN
Function ${FN}
  Exch $1
  Push $2
  System::Call 'kernel32::GetFileAttributesW(w r1) i.r2'
  StrCmp $2 -1 group_safe
  IntOp $2 $2 & 0x400
  StrCmp $2 0 group_safe
  StrCpy $1 "0"
  Goto group_done
  group_safe:
  StrCpy $1 "1"
  group_done:
  Pop $2
  Exch $1
FunctionEnd
!macroend
!ifndef TEST_BUILD
  !insertmacro DefineIsShortcutGroupSafe IsShortcutGroupSafe
  !insertmacro DefineIsShortcutGroupSafe un.IsShortcutGroupSafe
!endif

Function ValidateInstallTarget
  StrCpy $LegacyOwnedInstall "0"
  Push "$INSTDIR"
  Call CheckInstallDirectory
  ; A matching marker denotes one of our previous installations. Otherwise
  ; require a new folder or one without colliding program files.
  IfFileExists "$INSTDIR\.lessonscribe-install" read_marker check_collision
  read_marker:
    ClearErrors
    FileOpen $0 "$INSTDIR\.lessonscribe-install" r
    IfErrors conflict
    FileRead $0 $1
    FileClose $0
    StrCmp $1 "${INSTALL_MARKER}" known_target conflict
  known_target:
    StrCpy $LegacyOwnedInstall "1"
    !ifdef RELEASE_REVISION_2
      !include "${LEGACY_DLL_CHECKS}"
      Goto target_ok
      legacy_conflict:
        MessageBox MB_ICONINFORMATION "检测到旧版随堂听写的程序文件。请先在 Windows 的「设置 → 应用 → 已安装的应用」中卸载旧版，再运行此安装包。卸载时会保留课堂记录和个人设置。" /SD IDOK
        SetErrorLevel 1638
        IfSilent 0 +2
        Quit
        Abort
    !else
      Goto target_ok
    !endif
  check_collision:
    IfFileExists "$INSTDIR\${APP_EXE}" conflict
    IfFileExists "$INSTDIR\_internal\*.*" conflict
    IfFileExists "$INSTDIR\${SHORTCUT_NAME}.lnk" conflict
    IfFileExists "$INSTDIR\使用说明.lnk" conflict
    IfFileExists "$INSTDIR\Uninstall.exe" conflict target_ok
  conflict:
    MessageBox MB_ICONSTOP "此安装目录中已有其他程序文件。请选择一个新的 ${PRODUCT_NAME} 专用文件夹。" /SD IDOK
    SetErrorLevel 1
    Abort
  target_ok:
    !include "${INSTALL_DIRECTORY_CHECKS}"
FunctionEnd

Section "${PRODUCT_NAME}" SEC_MAIN
  SectionIn RO
  Call ValidateInstallTarget
  ClearErrors
  SetOutPath "$INSTDIR"
  IfErrors install_failed
  FileOpen $0 "$INSTDIR\.lessonscribe-install" w
  IfErrors install_failed
  FileWrite $0 "${INSTALL_MARKER}"
  FileClose $0
  IfErrors install_failed
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  IfErrors install_failed

  ; No runtime profile is copied here. This payload is a clean frozen build.
  ClearErrors
  File /r "${PAYLOAD}\*.*"
  IfErrors install_failed

  SetOutPath "$INSTDIR"
  ; A friendly launcher is visible in the installed directory itself.
  CreateShortCut "$INSTDIR\${SHORTCUT_NAME}.lnk" "$INSTDIR\${APP_EXE}"
  CreateShortCut "$INSTDIR\使用说明.lnk" "$INSTDIR\${HELP_REL}"
  IfErrors install_failed
  ; Remove only the old, exact launcher name from a previously marked install.
  StrCmp $LegacyOwnedInstall "1" 0 +2
  Delete "$INSTDIR\${LEGACY_NAME}.lnk"
  ClearErrors

  !ifndef TEST_BUILD
    ; Keep a personal/development shortcut of the same name untouched.
    ; Our previous registration may reuse only our own recorded names. Keep
    ; legacy links until the new ones and registration have been set up.
    StrCpy $LegacyDesktopShortcut ""
    StrCpy $LegacyStartGroup ""
    ReadRegStr $0 HKCU "${ARP_KEY}" "InstallLocation"
    StrCmp $0 $INSTDIR 0 new_desktop_shortcut
    ReadRegStr $DesktopShortcut HKCU "${ARP_KEY}" "DesktopShortcut"
    StrCmp $DesktopShortcut "$DESKTOP\${SHORTCUT_NAME}.lnk" choose_start_group
    StrCmp $DesktopShortcut "$DESKTOP\${SHORTCUT_NAME}（桌面应用）.lnk" choose_start_group
    StrCmp $DesktopShortcut "$DESKTOP\${LEGACY_NAME}.lnk" remember_legacy_desktop
    StrCmp $DesktopShortcut "$DESKTOP\${LEGACY_NAME}（桌面应用）.lnk" remember_legacy_desktop new_desktop_shortcut
  remember_legacy_desktop:
    StrCpy $LegacyDesktopShortcut $DesktopShortcut
  new_desktop_shortcut:
    StrCpy $DesktopShortcut "$DESKTOP\${SHORTCUT_NAME}.lnk"
    IfFileExists "$DesktopShortcut" 0 choose_start_group
    StrCpy $DesktopShortcut "$DESKTOP\${SHORTCUT_NAME}（桌面应用）.lnk"
    IfFileExists "$DesktopShortcut" 0 choose_start_group
    ; Both brand names are occupied: preserve the recorded legacy link rather
    ; than overwrite an unrelated shortcut or remove the user's only shortcut.
    StrCpy $DesktopShortcut $LegacyDesktopShortcut
  choose_start_group:
    StrCmp $0 $INSTDIR 0 new_start_group
    ReadRegStr $StartGroup HKCU "${ARP_KEY}" "StartGroup"
    StrCmp $StartGroup "$SMPROGRAMS\${SHORTCUT_NAME}" check_owned_start_group
    StrCmp $StartGroup "$SMPROGRAMS\${SHORTCUT_NAME}（桌面应用）" check_owned_start_group
    StrCmp $StartGroup "$SMPROGRAMS\${LEGACY_NAME}" remember_legacy_group
    StrCmp $StartGroup "$SMPROGRAMS\${LEGACY_NAME}（桌面应用）" remember_legacy_group new_start_group
  check_owned_start_group:
    Push $StartGroup
    Call IsShortcutGroupSafe
    Pop $2
    StrCmp $2 "1" create_links new_start_group
  remember_legacy_group:
    Push $StartGroup
    Call IsShortcutGroupSafe
    Pop $2
    StrCmp $2 "1" 0 new_start_group
    StrCpy $LegacyStartGroup $StartGroup
  new_start_group:
    StrCpy $StartGroup "$SMPROGRAMS\${SHORTCUT_NAME}"
    Push $StartGroup
    Call IsShortcutGroupSafe
    Pop $2
    StrCmp $2 "1" 0 alternate_start_group
    IfFileExists "$StartGroup\*.*" alternate_start_group
    IfFileExists "$StartGroup" alternate_start_group create_links
  alternate_start_group:
    StrCpy $StartGroup "$SMPROGRAMS\${SHORTCUT_NAME}（桌面应用）"
    Push $StartGroup
    Call IsShortcutGroupSafe
    Pop $2
    StrCmp $2 "1" 0 fallback_start_group
    IfFileExists "$StartGroup\*.*" fallback_start_group
    IfFileExists "$StartGroup" fallback_start_group create_links
  fallback_start_group:
    StrCpy $StartGroup $LegacyStartGroup
  create_links:
    ClearErrors
    StrCmp $StartGroup "" no_start_group
    StrCmp $StartGroup $LegacyStartGroup no_start_group
    CreateDirectory "$StartGroup"
    CreateShortCut "$StartGroup\${SHORTCUT_NAME}.lnk" "$INSTDIR\${APP_EXE}"
    CreateShortCut "$StartGroup\使用说明.lnk" "$INSTDIR\${HELP_REL}"
    CreateShortCut "$StartGroup\卸载${SHORTCUT_NAME}.lnk" "$INSTDIR\Uninstall.exe"
  no_start_group:
    StrCmp $DesktopShortcut "" no_desktop_shortcut
    StrCmp $DesktopShortcut $LegacyDesktopShortcut no_desktop_shortcut
    CreateShortCut "$DesktopShortcut" "$INSTDIR\${APP_EXE}"
  no_desktop_shortcut:
    IfErrors install_failed

    WriteRegStr HKCU "${ARP_KEY}" "DisplayName" "${PRODUCT_NAME}"
    WriteRegStr HKCU "${ARP_KEY}" "DisplayVersion" "${PRODUCT_VERSION}"
    WriteRegStr HKCU "${ARP_KEY}" "Publisher" "${PRODUCT_NAME}"
    WriteRegStr HKCU "${ARP_KEY}" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "${ARP_KEY}" "DesktopShortcut" "$DesktopShortcut"
    WriteRegStr HKCU "${ARP_KEY}" "StartGroup" "$StartGroup"
    WriteRegStr HKCU "${ARP_KEY}" "DisplayIcon" "$INSTDIR\${APP_EXE},0"
    WriteRegStr HKCU "${ARP_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
    WriteRegStr HKCU "${ARP_KEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
    WriteRegDWORD HKCU "${ARP_KEY}" "EstimatedSize" ${APP_SIZE_KB}
    WriteRegDWORD HKCU "${ARP_KEY}" "NoModify" 1
    WriteRegDWORD HKCU "${ARP_KEY}" "NoRepair" 1
    IfErrors install_failed

    ; All new shortcuts/registration are ready. Clean only exact legacy names
    ; recorded for this installation, and remove only an empty legacy group.
    StrCmp $LegacyDesktopShortcut "" migrate_old_start_group
    StrCmp $LegacyDesktopShortcut $DesktopShortcut migrate_old_start_group
    Delete "$LegacyDesktopShortcut"
  migrate_old_start_group:
    StrCmp $LegacyStartGroup "" shortcut_migration_done
    StrCmp $LegacyStartGroup $StartGroup shortcut_migration_done
    Push $LegacyStartGroup
    Call IsShortcutGroupSafe
    Pop $2
    StrCmp $2 "1" 0 shortcut_migration_done
    Delete "$LegacyStartGroup\${LEGACY_NAME}.lnk"
    Delete "$LegacyStartGroup\使用说明.lnk"
    Delete "$LegacyStartGroup\卸载${LEGACY_NAME}.lnk"
    RMDir "$LegacyStartGroup"
  shortcut_migration_done:
    ClearErrors
  !endif
  Goto install_done
  install_failed:
    MessageBox MB_ICONSTOP "安装未完成。请确认 ${PRODUCT_NAME} 已关闭、安装目录可写且磁盘空间充足，然后重新运行安装程序。" /SD IDOK
    SetErrorLevel 2
    Abort
  install_done:
SectionEnd

Function un.CheckDirectory
  Exch $0
  Push $1
  System::Call 'kernel32::GetFileAttributesW(w r0) i.r1'
  StrCmp $1 -1 un_dir_ok
  IntOp $1 $1 & 0x400
  IntCmp $1 0 un_dir_ok
  MessageBox MB_ICONSTOP "程序目录包含链接或重解析点。为保护数据，卸载已停止。" /SD IDOK
  SetErrorLevel 1
  Abort
  un_dir_ok:
  Pop $1
  Pop $0
FunctionEnd

Function un.onInit
  SetShellVarContext current
  SetRegView 64
  Push "$INSTDIR"
  Call un.CheckDirectory
  ClearErrors
  FileOpen $0 "$INSTDIR\.lessonscribe-install" r
  IfErrors unknown_install
  FileRead $0 $1
  FileClose $0
  StrCmp $1 "${INSTALL_MARKER}" known_install
  unknown_install:
    MessageBox MB_ICONSTOP "此目录不是已识别的 ${PRODUCT_NAME} 安装目录，已取消卸载。" /SD IDOK
    SetErrorLevel 1
    Abort
  known_install:
    !include "${UNINSTALL_DIRECTORY_CHECKS}"
FunctionEnd

Section "Uninstall"
  SetOutPath "$TEMP"
  ClearErrors
  ; Only build-time payload files are removed; no recursive directory delete.
  !include "${UNINSTALL_FILES}"
  IfErrors uninstall_failed

  Delete "$INSTDIR\${SHORTCUT_NAME}.lnk"
  Delete "$INSTDIR\使用说明.lnk"
  !include "${UNINSTALL_DIRS}"

  !ifndef TEST_BUILD
    ; An uninstall from an old/different directory must not remove a newer
    ; installation's shortcuts or registration.
    ReadRegStr $0 HKCU "${ARP_KEY}" "InstallLocation"
    StrCmp $0 $INSTDIR 0 skip_registration_cleanup
    ReadRegStr $StartGroup HKCU "${ARP_KEY}" "StartGroup"
    StrCmp $StartGroup "$SMPROGRAMS\${SHORTCUT_NAME}" remove_start_group
    StrCmp $StartGroup "$SMPROGRAMS\${SHORTCUT_NAME}（桌面应用）" remove_start_group
    StrCmp $StartGroup "$SMPROGRAMS\${LEGACY_NAME}" remove_start_group
    StrCmp $StartGroup "$SMPROGRAMS\${LEGACY_NAME}（桌面应用）" remove_start_group remove_desktop
  remove_start_group:
    Push $StartGroup
    Call un.IsShortcutGroupSafe
    Pop $2
    StrCmp $2 "1" 0 remove_desktop
    StrCmp $StartGroup "$SMPROGRAMS\${LEGACY_NAME}" remove_legacy_start_group
    StrCmp $StartGroup "$SMPROGRAMS\${LEGACY_NAME}（桌面应用）" remove_legacy_start_group
    Delete "$StartGroup\${SHORTCUT_NAME}.lnk"
    Delete "$StartGroup\卸载${SHORTCUT_NAME}.lnk"
    Goto remove_group_common
  remove_legacy_start_group:
    Delete "$StartGroup\${LEGACY_NAME}.lnk"
    Delete "$StartGroup\卸载${LEGACY_NAME}.lnk"
  remove_group_common:
    Delete "$StartGroup\使用说明.lnk"
    RMDir "$StartGroup"
  remove_desktop:
    ReadRegStr $DesktopShortcut HKCU "${ARP_KEY}" "DesktopShortcut"
    StrCmp $DesktopShortcut "$DESKTOP\${SHORTCUT_NAME}.lnk" remove_desktop_link
    StrCmp $DesktopShortcut "$DESKTOP\${SHORTCUT_NAME}（桌面应用）.lnk" remove_desktop_link
    StrCmp $DesktopShortcut "$DESKTOP\${LEGACY_NAME}.lnk" remove_desktop_link
    StrCmp $DesktopShortcut "$DESKTOP\${LEGACY_NAME}（桌面应用）.lnk" remove_desktop_link remove_registration
  remove_desktop_link:
    Delete "$DesktopShortcut"
  remove_registration:
    DeleteRegKey HKCU "${ARP_KEY}"
    skip_registration_cleanup:
  !endif

  Delete "$INSTDIR\.lessonscribe-install"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  Goto uninstall_done
  uninstall_failed:
    MessageBox MB_ICONSTOP "部分程序文件无法移除。请关闭 ${PRODUCT_NAME} 后重新运行卸载程序。个人数据不会被删除。" /SD IDOK
    SetErrorLevel 2
    Abort
  uninstall_done:
SectionEnd

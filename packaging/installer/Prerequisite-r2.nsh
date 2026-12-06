!define VC_DOWNLOAD_URL "https://aka.ms/vc14/vc_redist.x64.exe"

; This installer is a 32-bit process. Sysnative selects the machine's native
; system directory; x86 copies in SysWOW64 cannot satisfy the x64 application.
!macro RequiredVcFile filename token
  ClearErrors
  GetDLLVersion "$WINDIR\Sysnative\${filename}" $0 $1
  IfErrors vc_missing
  ; Build baseline 14.44.35229.0; local release tests used 14.51.36247.0.
  IntCmpU $0 0x000E002C 0 vc_missing vc_ok_${token}
  IntCmpU $1 0x899D0000 vc_ok_${token} vc_missing vc_ok_${token}
  vc_ok_${token}:
!macroend

Function CheckSystemVc
  !insertmacro RequiredVcFile "MSVCP140.dll" msvcp
  !insertmacro RequiredVcFile "MSVCP140_1.dll" msvcp1
  !insertmacro RequiredVcFile "VCRUNTIME140.dll" vcruntime
  !insertmacro RequiredVcFile "VCRUNTIME140_1.dll" vcruntime1
  Push 1
  Return
  vc_missing:
    Push 0
FunctionEnd

Function RequireVCRuntime
  !ifdef TEST_BUILD
    ; Fixtures can simulate a missing runtime and keep the browser closed.
    ; Dialogs and all replies use the real installation flow.
    ReadEnvStr $8 "LESSONSCRIBE_FIXTURE_VC"
    StrCpy $9 0
  !endif
  check_again:
    Call CheckSystemVc
    Pop $0
    !ifdef TEST_BUILD
      StrCmp $8 "missing" 0 +2
      StrCpy $0 0
      StrCmp $8 "missing-once" 0 +3
      StrCmp $9 1 +2
      StrCpy $0 0
    !endif
    StrCmp $0 1 vc_ready
    IfSilent vc_unavailable
    MessageBox MB_OKCANCEL|MB_ICONINFORMATION "${PRODUCT_NAME} 需要微软 Visual C++ 运行库（64 位）。点「确定」打开微软官方下载，在下载的安装程序里点「安装」，然后回到这里点「重试」。" /SD IDCANCEL IDCANCEL vc_cancel
    open_download:
      !ifdef TEST_BUILD
        StrCmp $8 "missing-once" 0 +3
        StrCpy $9 1
        Goto await_install
      !endif
      ClearErrors
      ExecShell "open" "${VC_DOWNLOAD_URL}"
      IfErrors download_error
      Goto await_install
    download_error:
      MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "未能打开微软下载链接。可手动访问 ${VC_DOWNLOAD_URL}。点「重试」再次打开下载链接。" /SD IDCANCEL IDRETRY open_download
      Goto vc_cancel
    await_install:
      MessageBox MB_RETRYCANCEL|MB_ICONINFORMATION "请先完成微软运行库安装，然后点「重试」继续安装 ${PRODUCT_NAME}。" /SD IDCANCEL IDRETRY check_again
      Goto vc_cancel
    vc_unavailable:
      SetErrorLevel 5100
      Quit
    vc_cancel:
      SetErrorLevel 1602
      Quit
    vc_ready:
FunctionEnd

"""Headless-window regressions for the companion settings and app integration."""
from pathlib import Path
import json
import tempfile
import time
import tkinter as tk
from tkinter import simpledialog, ttk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from lesson_scribe import app, storage, companion, codex_link, harness_desktop, local_translate, web_companion
from lesson_scribe.audio import AudioDevice
from lesson_scribe.cards import TranscriptCard
from lesson_scribe.companion_dialog import CompanionDialog


def _hidden_dialog(self,parent,title=None):
    tk.Toplevel.__init__(self,parent)
    self.withdraw()
    self.parent=parent
    pane=ttk.Frame(self)
    pane.pack(fill="both")
    self.body(pane)
    self.buttonbox()


class CompanionDialogTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root=tk.Tk()
            self.root.withdraw()
        except tk.TclError:
            self.skipTest("Tk display not available")
        self.addCleanup(self.destroy_root)
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)
        settings=patch.object(storage,"SETTINGS",self.path/"settings.json")
        settings.start()
        self.addCleanup(settings.stop)

    def destroy_root(self):
        for handle in self.root.tk.call("after","info"):
            self.root.tk.call("after","cancel",handle)
        self.root.destroy()

    def wait_dialog(self,dialog):
        deadline=time.monotonic()+4
        while time.monotonic()<deadline:
            self.root.update()
            if not dialog.busy and dialog._detect_job is None:
                self.root.update()
                return
            time.sleep(.015)
        self.fail("dialog async operation timed out")

    def test_settings_modes_and_generic_target_binding(self):
        target="11111111-1111-4111-8111-111111111111"
        desktop=Mock()
        desktop.connected=True
        desktop.connect.return_value=[("synthetic-harness-chat","合成课堂")]
        desktop.list_targets.return_value=desktop.connect.return_value
        with patch.object(simpledialog.Dialog,"__init__",_hidden_dialog), \
             patch.object(codex_link,"discover",return_value=("已检测到","fake.exe")), \
             patch.object(codex_link,"list_targets",return_value=[(target,"合成课堂")]), \
             patch.object(harness_desktop,"DesktopConnection",return_value=desktop), \
             patch.object(local_translate,"availability",return_value="测试就绪"), \
             patch("lesson_scribe.companion_dialog.messagebox.askyesno",return_value=True), \
             patch.object(companion,"load_api_secret",return_value=None):
            dialog=CompanionDialog(self.root,companion.config_defaults())
            try:
                self.assertEqual(dialog.mode.get(),"关闭")
                self.assertIsNone(dialog.style_box)
                for label in ("Codex","DeepSeek Harness","内置 API 翻译","本机离线翻译","关闭"):
                    dialog.mode.set(label)
                    dialog.render()
                    self.wait_dialog(dialog)
                    if label in ("Codex", "DeepSeek Harness"):
                        self.assertEqual(dialog.style_box["values"],("快速翻译","标准翻译","深入讲解"))
                        self.assertEqual(dialog.style.get(),"标准翻译")
                    else:
                        self.assertIsNone(dialog.style_box)
                    if label=="Codex":
                        self.assertTrue(dialog.target_box["values"])
                        self.assertEqual(dialog.target_id.get(),"")
                        dialog.target_box.current(0)
                        dialog.choose_target()
                        self.assertEqual(dialog.target_id.get(),target)
                        self.assertTrue(dialog.validate())
                        self.assertEqual(companion.get_config()["codex_target"],target)
                        dialog.result=None
                    if label=="内置 API 翻译":
                        dialog.fill_deepseek()
                        self.assertEqual(dialog.model.get(),"deepseek-flash")
                    if label=="DeepSeek Harness":
                        self.assertIn("桌面版已连接",dialog.status.get())
                        self.assertEqual(dialog.target_box["values"],("合成课堂",))
                        self.assertFalse(dialog.web_expanded)
                        self.assertEqual(dialog.target_id.get(),"")
                        dialog.target_box.current(0)
                        dialog.choose_target()
                        self.assertTrue(dialog.validate())
                        desktop.bind.assert_called_once_with("synthetic-harness-chat")
                        self.assertEqual(companion.get_config()["harness_target"],"synthetic-harness-chat")
                        dialog.result=None
            finally:
                dialog.cancel()

    def test_three_styles_persist_across_modes_and_reopening(self):
        target="11111111-1111-4111-8111-111111111111"
        config=companion.config_defaults()
        config.update(mode="codex",codex_target=target,codex_title="合成课堂")
        config.pop("style",None)  # exercise pre-upgrade settings
        with patch.object(simpledialog.Dialog,"__init__",_hidden_dialog), \
             patch.object(codex_link,"discover",return_value=("已检测到","fake.exe")), \
             patch.object(codex_link,"list_targets",return_value=[(target,"合成课堂")]), \
             patch.object(local_translate,"availability",return_value="测试就绪"), \
             patch("lesson_scribe.companion_dialog.messagebox.askyesno",return_value=True) as confirm:
            dialog=CompanionDialog(self.root,config)
            try:
                self.wait_dialog(dialog)
                self.assertEqual(dialog.style.get(),"标准翻译")
                for index,(style,label) in enumerate((("rapid","快速翻译"),("balanced","标准翻译"),("explain","深入讲解"))):
                    dialog.style_box.current(index)
                    dialog.update_style_description()
                    self.assertEqual(dialog.style.get(),label)
                    self.assertEqual(dialog.style_description.get(),companion.STYLE_DESCRIPTIONS[style])
                    self.assertTrue(dialog.validate())
                    self.assertEqual(companion.get_config()["style"],style)
                confirm.assert_not_called()  # changes in style do not change the authorized destination
                dialog.mode.set("本机离线翻译")
                dialog.render()
                self.wait_dialog(dialog)
                self.assertIsNone(dialog.style_box)
                self.assertTrue(dialog.validate())
                self.assertEqual(companion.get_config()["style"],"explain")
            finally:
                dialog.cancel()
            reopened=CompanionDialog(self.root,companion.get_config())
            try:
                self.wait_dialog(reopened)
                self.assertIsNone(reopened.style_box)
                reopened.mode.set("Codex")
                reopened.render()
                self.wait_dialog(reopened)
                self.assertEqual(reopened.style.get(),"深入讲解")
                self.assertEqual(reopened.style_description.get(),companion.STYLE_DESCRIPTIONS["explain"])
            finally:
                reopened.cancel()

    def test_checkpoint_option_defaults_new_bindings_on_and_existing_legacy_off(self):
        target="11111111-1111-4111-8111-111111111111"
        config=companion.config_defaults()
        with patch.object(simpledialog.Dialog,"__init__",_hidden_dialog), \
             patch.object(codex_link,"list_targets",return_value=[(target,"合成课堂")]), \
             patch.object(codex_link,"discover",return_value=("已检测到","fake.exe")), \
             patch("lesson_scribe.companion_dialog.messagebox.askyesno",return_value=True):
            dialog=CompanionDialog(self.root,config)
            try:
                self.assertIsNone(dialog.checkpoint_box)
                dialog.mode.set("Codex")
                dialog.render()
                self.wait_dialog(dialog)
                self.assertTrue(dialog.checkpoint_enabled.get())
                dialog.target_box.current(0)
                dialog.choose_target()
                self.assertTrue(dialog.validate())
                self.assertEqual(companion.get_config()["checkpoints"],"on")
            finally:
                dialog.cancel()
            legacy=companion.config_defaults()
            legacy.update(mode="codex",codex_target=target,codex_title="合成课堂")
            legacy.pop("checkpoints",None)
            dialog=CompanionDialog(self.root,legacy)
            try:
                self.wait_dialog(dialog)
                self.assertFalse(dialog.checkpoint_enabled.get())
                dialog.checkpoint_box.invoke()
                self.assertTrue(dialog.checkpoint_enabled.get())
                self.assertTrue(dialog.validate())
                self.assertEqual(companion.get_config()["checkpoints"],"on")
            finally:
                dialog.cancel()

    def test_web_dialog_auto_discovers_only_explicitly_bound_provider_chats(self):
        bridge=Mock()
        bridge.start.return_value=bridge
        bridge.paired=True
        bridge.connected=True
        bridge.list_targets.side_effect=lambda provider,**kwargs:[(provider+"-test","合成课堂 "+provider)]
        bridge.begin_pairing.return_value="01234567"
        with patch.object(simpledialog.Dialog,"__init__",_hidden_dialog), \
             patch.object(web_companion,"get_bridge",return_value=bridge), \
             patch("lesson_scribe.companion_dialog.messagebox.askyesno",return_value=True) as confirm:
            dialog=CompanionDialog(self.root,companion.config_defaults())
            try:
                for mode,provider in companion.WEB_MODES.items():
                    dialog.mode.set(companion.LABELS[mode])
                    dialog.render()
                    self.wait_dialog(dialog)
                    self.assertEqual(dialog.target_box["values"],("合成课堂 "+provider,))
                    self.assertEqual(dialog.target_id.get(),provider+"-test")
                    self.assertIs(dialog.target_box.master,dialog._target_bar)
                    self.assertEqual(dialog._target_bar.winfo_manager(),"grid")
                    self.assertFalse(dialog._web_setup_open)
                    self.assertEqual(dialog.web_setup_frame.winfo_manager(),"")
                    dialog.toggle_web_setup()
                    self.assertTrue(dialog._web_setup_open)
                    self.assertEqual(dialog.web_setup_frame.winfo_manager(),"grid")
                    self.assertEqual(dialog.style_box["values"],("快速翻译","标准翻译","深入讲解"))
                    dialog.style_box.current(2)
                    self.assertTrue(dialog.validate())
                    saved=companion.get_config()
                    self.assertEqual(saved["mode"],mode)
                    self.assertEqual(saved[mode+"_target"],provider+"-test")
                    self.assertEqual(saved["style"],"explain")
                    dialog.result=None
                dialog.pair_web_browser()
                self.wait_dialog(dialog)
                self.assertEqual(dialog.web_code.get(),"01234567")
                bridge.begin_pairing.assert_called_once_with(allow_auto=True)
                self.assertNotIn("01234567",storage.SETTINGS.read_text(encoding="utf-8"))
                self.assertEqual(confirm.call_count,3)
            finally:
                dialog.cancel()
            bridge.close.assert_called_once()

    def test_web_dialog_retains_saved_binding_during_temporary_disconnect(self):
        bridge=Mock()
        bridge.start.return_value=bridge; bridge.paired=True; bridge.connected=False
        bridge.list_targets.side_effect=lambda provider,include_stale=False:[("saved-chat","合成课堂")] if include_stale or bridge.connected else []
        config=companion.config_defaults()
        config.update(mode="doubao_web",doubao_web_target="saved-chat",doubao_web_title="合成课堂")
        with patch.object(simpledialog.Dialog,"__init__",_hidden_dialog), \
             patch.object(web_companion,"get_bridge",return_value=bridge), \
             patch("lesson_scribe.companion_dialog.messagebox.askyesno") as confirm:
            dialog=CompanionDialog(self.root,config)
            try:
                self.wait_dialog(dialog)
                self.assertEqual(dialog.target_id.get(),"saved-chat")
                self.assertIn("绑定已保留",dialog.status.get())
                self.assertTrue(dialog.validate())
                confirm.assert_not_called()
                bridge.connected=True
                dialog.display_web_targets("doubao_web",bridge,bridge.list_targets("doubao",include_stale=True))
                self.assertEqual(dialog.target_id.get(),"saved-chat")
                self.assertIn("Edge 已连接",dialog.status.get())
            finally:
                dialog.cancel()

    def test_web_new_cached_binding_real_save_keeps_bridge_and_exact_target(self):
        """Exercise Tk's actual Save → cancel teardown → App commit lifecycle."""
        target="synthetic-explicit-binding"
        bridge=Mock(); bridge.start.return_value=bridge; bridge.paired=True; bridge.connected=True
        bridge.list_targets.side_effect=lambda provider,include_stale=False: [(target,"合成课堂")] if (
            provider=="doubao" and (include_stale or bridge.connected)) else []
        ui=app.App.__new__(app.App)
        ui.root=self.root; ui.active=False; ui.closing=False; ui.harness_connection=None; ui.web_bridge=None
        ui.companion_config=companion.config_defaults()
        ui.companion_worker=SimpleNamespace(pending=0); ui.companion_status=Mock()

        def open_and_save(parent,config,connection):
            dialog=CompanionDialog(parent,config,connection)
            dialog.mode.set("豆包网页版")
            dialog.render()
            self.wait_dialog(dialog)
            self.assertEqual(dialog.target_id.get(),target)
            # The user selected an explicitly bound tab while it was live.
            # The next browser heartbeat may be delayed while saving.
            bridge.connected=False
            dialog.initial_focus=dialog.selector
            dialog.ok()
            self.assertIsNotNone(dialog.result)
            self.assertFalse(dialog.winfo_exists())
            return dialog

        with patch.object(simpledialog.Dialog,"__init__",_hidden_dialog), \
             patch.object(web_companion,"get_bridge",return_value=bridge), \
             patch("lesson_scribe.companion_dialog.CompanionDialog",side_effect=open_and_save), \
             patch("lesson_scribe.companion_dialog.messagebox.askyesno",return_value=True) as confirm, \
             patch("lesson_scribe.companion_dialog.messagebox.showerror") as error:
            ui.edit_companion()
            error.assert_not_called()
            confirm.assert_called_once()
            bridge.close.assert_not_called()
            bridge.send.assert_not_called()
            self.assertIs(ui.web_bridge,bridge)
            self.assertEqual(ui.companion_config["doubao_web_target"],target)
            self.assertEqual(companion.get_config()["doubao_web_target"],target)
            self.assertIn("等待浏览器恢复",ui.browser_target_status())
            bridge.connected=True
            self.assertEqual(ui.browser_target_status(),"")

    def test_web_saved_selection_can_save_before_first_browser_snapshot(self):
        target="synthetic-saved-binding"
        bridge=Mock(); bridge.start.return_value=bridge; bridge.paired=True; bridge.connected=False
        bridge.list_targets.return_value=[]
        config=companion.config_defaults()
        config.update(mode="doubao_web",doubao_web_target=target,doubao_web_title="合成课堂")
        with patch.object(simpledialog.Dialog,"__init__",_hidden_dialog), \
             patch.object(web_companion,"get_bridge",return_value=bridge), \
             patch("lesson_scribe.companion_dialog.messagebox.askyesno") as confirm, \
             patch("lesson_scribe.companion_dialog.messagebox.showerror") as error:
            dialog=CompanionDialog(self.root,config)
            try:
                self.wait_dialog(dialog)
                self.assertEqual(dialog.target_id.get(),target)
                self.assertTrue(dialog.validate())
                self.assertEqual(companion.get_config()["doubao_web_target"],target)
                confirm.assert_not_called()
                error.assert_not_called()
                dialog.cancel()
            finally:
                if dialog.winfo_exists():
                    dialog.cancel()
            bridge.close.assert_not_called()
            ui=app.App.__new__(app.App)
            ui.companion_config=companion.get_config()
            # The persisted choice alone is not authority to send anything.
            with self.assertRaises(companion.CompanionError):
                ui.companion_route()
            bridge.send.assert_not_called()

    def test_web_saved_target_is_not_authorized_by_fresh_empty_snapshot(self):
        target="synthetic-unbound-chat"
        bridge=Mock(); bridge.start.return_value=bridge; bridge.paired=True; bridge.connected=True
        bridge.list_targets.return_value=[]
        config=companion.config_defaults()
        config.update(mode="doubao_web",doubao_web_target=target,doubao_web_title="合成课堂")
        with patch.object(simpledialog.Dialog,"__init__",_hidden_dialog), \
             patch.object(web_companion,"get_bridge",return_value=bridge), \
             patch("lesson_scribe.companion_dialog.messagebox.showerror") as error:
            dialog=CompanionDialog(self.root,config)
            try:
                self.wait_dialog(dialog)
                self.assertFalse(dialog.validate())
                error.assert_called_once()
            finally:
                dialog.cancel()
            ui=app.App.__new__(app.App)
            ui.companion_config=config
            with self.assertRaises(companion.CompanionError):
                ui.companion_route()
            bridge.send.assert_not_called()

    def test_web_saved_chat_not_silently_switched_to_different_binding(self):
        target="synthetic-original-chat"
        bridge=Mock(); bridge.start.return_value=bridge; bridge.paired=True; bridge.connected=True
        bridge.list_targets.return_value=[("synthetic-other-chat","别的聊天")]
        config=companion.config_defaults()
        config.update(mode="doubao_web",doubao_web_target=target,doubao_web_title="原聊天")
        with patch.object(simpledialog.Dialog,"__init__",_hidden_dialog), \
             patch.object(web_companion,"get_bridge",return_value=bridge), \
             patch("lesson_scribe.companion_dialog.messagebox.askyesno",return_value=True) as confirm, \
             patch("lesson_scribe.companion_dialog.messagebox.showerror") as error:
            dialog=CompanionDialog(self.root,config)
            try:
                self.wait_dialog(dialog)
                self.assertNotEqual(dialog.target_id.get(),"synthetic-other-chat")
                self.assertFalse(dialog.validate())
                confirm.assert_not_called()
                error.assert_called_once()
                # A user-initiated choice can still switch to the other bound chat.
                matching=[index for index,text in enumerate(dialog.target_box["values"]) if text=="别的聊天"]
                self.assertEqual(len(matching),1)
                dialog.target_box.current(matching[0]); dialog.choose_target()
                self.assertEqual(dialog.target_id.get(),"synthetic-other-chat")
                self.assertTrue(dialog.validate())
                confirm.assert_called_once()
                self.assertEqual(companion.get_config()["doubao_web_target"],"synthetic-other-chat")
            finally:
                dialog.cancel()

    def test_web_routes_keep_provider_target_and_style_and_reject_stale_binding(self):
        ui=app.App.__new__(app.App)
        ui.companion_config=companion.config_defaults()
        bridge=Mock()
        bridge.start.return_value=bridge
        bridge.send.return_value="test-receipt"
        with patch.object(web_companion,"get_bridge",return_value=bridge):
            for mode,provider in companion.WEB_MODES.items():
                target=provider+"-test"
                ui.companion_config.update(mode=mode,style="rapid",**{mode+"_target":target})
                bridge.list_targets.return_value=[(target,"课堂")]
                route=ui.companion_route()
                self.assertEqual(route.style,"rapid")
                self.assertFalse(route.external_text_only)
                self.assertEqual(route.operation(route.target,"test prompt"),"test-receipt")
                bridge.send.assert_called_with(provider,target,"test prompt")
                bridge.list_targets.return_value=[("other-chat","其他")]
                with self.assertRaisesRegex(companion.CompanionError,"未连接"):
                    ui.companion_route()

    def test_web_route_can_wait_for_cached_original_binding(self):
        ui=app.App.__new__(app.App)
        ui.companion_config=companion.config_defaults()
        ui.companion_config.update(mode="doubao_web",doubao_web_target="saved-chat")
        bridge=Mock(); bridge.start.return_value=bridge; bridge.connected=False
        bridge.list_targets.side_effect=lambda provider,include_stale=False:[("saved-chat","合成聊天")] if include_stale else []
        with patch.object(web_companion,"get_bridge",return_value=bridge):
            route=ui.companion_route()
        self.assertEqual(route.target,"saved-chat")
        self.assertIn("等待浏览器恢复",ui.browser_target_status())
        bridge.send.assert_not_called()  # choosing the route itself never sends

    def test_harness_reconnects_saved_chat_without_manual_authorization(self):
        ui=app.App.__new__(app.App)
        ui.companion_config=companion.config_defaults()
        ui.companion_config.update(mode="harness",harness_target="saved-chat",style="rapid")
        ui.harness_connection=None
        desktop=Mock()
        desktop.external_text_only=True
        desktop.connect.return_value=[("saved-chat","课堂"),("other-chat","其他")]
        with patch.object(harness_desktop,"DesktopConnection",return_value=desktop):
            route=ui.companion_route()
        desktop.bind.assert_called_once_with("saved-chat")
        self.assertIs(ui.harness_connection,desktop)
        self.assertEqual(route.mode,"harness")
        self.assertEqual(route.target,"saved-chat")
        self.assertTrue(route.external_text_only)
        self.assertEqual(route.style,"rapid")

    def test_companion_routes_style_only_for_external_chats(self):
        ui=app.App.__new__(app.App)
        config=companion.config_defaults()
        config.update(mode="codex",style="explain",codex_target="11111111-1111-4111-8111-111111111111")
        ui.companion_config=config
        ui.companion_status=Mock()
        ui.companion_worker=SimpleNamespace(pending=0)
        with patch.object(codex_link,"discover",return_value=("已检测到","fake.exe")):
            route=ui.companion_route()
        self.assertEqual(route.mode,"codex")
        self.assertEqual(route.style,"explain")
        self.assertFalse(route.external_text_only)
        ui.update_companion_status()
        self.assertIn("深入讲解",ui.companion_status.set.call_args.args[0])
        config.update(mode="harness",harness_target="saved-chat",style="balanced")
        web=SimpleNamespace(connected=True,send=Mock(name="web-send"))
        ui.harness_connection=web
        route=ui.companion_route()
        self.assertEqual(route.style,"balanced")
        self.assertFalse(route.external_text_only)
        self.assertIs(route.operation,web.send)
        config.update(mode="local",style="explain")
        with patch.object(local_translate,"discover",return_value=True), \
             patch.object(local_translate,"is_ready",return_value=True), \
             patch.object(local_translate,"translate",return_value="本机译文") as translate:
            route=ui.companion_route()
            self.assertEqual(route.operation("synthetic"),"本机译文")
            translate.assert_called_once_with("synthetic")
        self.assertEqual(route.style,companion.DEFAULT_STYLE)
        config.update(mode="api",endpoint="https://example.invalid",model="test-model")
        with patch.object(companion,"load_api_secret",return_value="fake-key"), \
             patch.object(companion,"translate_api",return_value="接口译文") as translate:
            route=ui.companion_route()
            self.assertEqual(route.operation("synthetic"),"接口译文")
            self.assertNotIn("style",translate.call_args.kwargs)
        self.assertEqual(route.style,companion.DEFAULT_STYLE)
        config["mode"]="off"
        self.assertIsNone(ui.companion_route())

    def test_local_route_checkpoint_capabilities_do_not_enable_old_harness_readback(self):
        ui=app.App.__new__(app.App)
        ui.companion_config=companion.config_defaults()
        ui.companion_config.update(mode="codex",checkpoints="on",
                                   codex_target="11111111-1111-4111-8111-111111111111")
        with patch.object(codex_link,"discover",return_value=("已检测到","fake.exe")):
            route=ui.companion_route()
        self.assertTrue(route.checkpoint_enabled)
        self.assertIs(route.checkpoint_read,codex_link.read_checkpoint)
        ui.companion_config.update(mode="harness",harness_target="saved")
        ui.harness_connection=SimpleNamespace(connected=True,send=Mock())
        route=ui.companion_route()
        self.assertTrue(route.checkpoint_enabled)
        self.assertIsNone(route.checkpoint_send)
        self.assertIsNone(route.checkpoint_read)
        ui.harness_connection=SimpleNamespace(connected=True,send=Mock(),supports_checkpoints=True,
                                              send_checkpoint=Mock(),read_checkpoint=Mock())
        route=ui.companion_route()
        self.assertIs(route.checkpoint_send,ui.harness_connection.send_checkpoint)
        self.assertIs(route.checkpoint_read,ui.harness_connection.read_checkpoint)

    def test_summary_button_gates_recording_and_requires_explicit_target_confirmation(self):
        target="11111111-1111-4111-8111-111111111111"
        with patch.object(app,"get_save_root",return_value=self.path/"empty"), \
             patch.object(app,"discover_devices",return_value=[AudioDevice(0,"Synthetic microphone",16000,1)]), \
             patch.object(app.App,"schedule_audio_expiry",lambda self:None):
            ui=app.App(self.root)
            self.assertEqual(ui.summary_button.cget("state"),"disabled")
            ui.companion_config.update(mode="codex",codex_target=target,codex_title="合成课堂")
            ui.directory=self.path/"sample"
            ui.session_kind="class"
            ui._summary_session_is_class=True
            ui.cards=[TranscriptCard(0,0,30,"Synthetic class.")]
            ui.active=True
            ui.update_summary_button()
            self.assertEqual(ui.summary_button.cget("state"),"disabled")
            route=companion.Route("codex",Mock(),target)
            with patch.object(ui,"companion_route",return_value=route) as resolve, \
                 patch.object(ui.companion_worker,"request_summary",return_value=True) as request, \
                 patch("lesson_scribe.app.messagebox.askyesno",return_value=False) as confirm:
                ui.summary_button.invoke()
                confirm.assert_not_called()
                ui.active=False
                ui.update_summary_button()
                self.assertEqual(ui.summary_button.cget("state"),"normal")
                resolve.assert_not_called()
                request.assert_not_called()
                ui.summary_button.invoke()
                self.assertIn("合成课堂",confirm.call_args.args[1])
                self.assertIn(target,confirm.call_args.args[1])
                self.assertIn("费用",confirm.call_args.args[1])
                resolve.assert_not_called()
                request.assert_not_called()
                confirm.return_value=True
                def queued(*_):
                    ui.companion_worker.pending=1
                    return True
                request.side_effect=queued
                ui.summary_button.invoke()
                resolve.assert_called_once_with()
                request.assert_called_once_with(ui.directory,route,tuple(ui.cards))
                self.assertEqual(ui.summary_button.cget("state"),"disabled")
                ui.summary_button.invoke()
                self.assertEqual(request.call_count,1)
                ui.companion_worker.pending=0
                ui.update_companion_status()
                self.assertEqual(ui.summary_button.cget("state"),"normal")
                ui.companion_config["mode"]="off"
                ui.update_companion_status()
                self.assertEqual(ui.summary_button.cget("state"),"disabled")
                ui.companion_config.update(mode="doubao_web",doubao_web_target="web-chat")
                ui.update_summary_button()
                self.assertEqual(ui.summary_button.cget("state"),"normal")

    def test_summary_button_accepts_restored_formal_class_not_import(self):
        target="11111111-1111-4111-8111-111111111111"
        config=companion.config_defaults()
        config.update(mode="codex",codex_target=target,codex_title="合成课堂")
        companion.save_config(config)
        folder=self.path/"classroom"/"2026-01-01"/"001"
        folder.mkdir(parents=True)
        (folder/"transcript.json").write_text(json.dumps({"lines":[{"start":0,"end":30,"text":"Synthetic lesson."}]}),encoding="utf-8")
        metadata=folder/"session.json"
        metadata.write_text(json.dumps({"kind":"class","chunk_seconds":30}),encoding="utf-8")
        with patch.object(app,"get_save_root",return_value=self.path/"classroom"), \
             patch.object(app,"discover_devices",return_value=[AudioDevice(0,"Synthetic microphone",16000,1)]), \
             patch.object(app.App,"schedule_audio_expiry",lambda self:None):
            ui=app.App(self.root)
            self.assertEqual(ui.summary_button.cget("state"),"normal")
            metadata.write_text(json.dumps({"kind":"import","chunk_seconds":30}),encoding="utf-8")
            ui.restore_last_session()
            self.assertEqual(ui.summary_button.cget("state"),"disabled")

    def test_local_prepare_ticket_is_canceled_when_settings_discarded(self):
        ticket=object()
        config=companion.config_defaults()
        config["mode"]="local"
        with patch.object(simpledialog.Dialog,"__init__",_hidden_dialog), \
             patch.object(local_translate,"availability",return_value="测试就绪"), \
             patch.object(local_translate,"reserve_prepare",return_value=ticket), \
             patch.object(local_translate,"prepare",return_value="测试完成") as prepare, \
             patch.object(local_translate,"cancel_prepare") as cancel:
            dialog=CompanionDialog(self.root,config)
            self.wait_dialog(dialog)
            dialog.prepare_local()
            self.wait_dialog(dialog)
            dialog.prepare_local()
            self.wait_dialog(dialog)
            dialog.cancel()
            self.assertEqual(prepare.call_count,2)
            self.assertTrue(all(call.kwargs=={"ticket":ticket} for call in prepare.call_args_list))
            cancel.assert_called_once_with(ticket)

    def test_saved_local_preparation_keeps_enabled_helper(self):
        ticket=object()
        config=companion.config_defaults()
        config["mode"]="local"
        with patch.object(simpledialog.Dialog,"__init__",_hidden_dialog), \
             patch.object(local_translate,"availability",return_value="测试就绪"), \
             patch.object(local_translate,"reserve_prepare",return_value=ticket), \
             patch.object(local_translate,"prepare",return_value="测试完成"), \
             patch.object(local_translate,"cancel_prepare") as cancel:
            dialog=CompanionDialog(self.root,config)
            self.wait_dialog(dialog)
            dialog.prepare_local()
            self.wait_dialog(dialog)
            self.assertTrue(dialog.validate())
            dialog.cancel()
            cancel.assert_not_called()

    def test_bilingual_app_output_and_test_recording_guard(self):
        with patch.object(app,"get_save_root",return_value=self.path/"empty"), \
             patch.object(app,"discover_devices",return_value=[AudioDevice(0,"Synthetic microphone",16000,1)]), \
             patch.object(app.App,"schedule_audio_expiry",lambda self:None):
            ui=app.App(self.root)
            self.root.update_idletasks()
            self.assertEqual(ui.companion_config["mode"],"off")
            self.assertEqual(ui.model.get(),"")
            folder=self.path/"sample"; folder.mkdir()
            ui.directory=folder
            ui.session_kind="class"
            ui.companion_worker.new_session(folder,companion.Route("local",lambda text:"这是虚构的测试。"))
            ui.companion_config["mode"]="local"
            ui.events.put(("cards",[TranscriptCard(0,0,30,"This is a synthetic test.")]))
            ui.poll()
            # Bounded wait to ensure a regression cannot deadlock the suite.
            deadline=time.monotonic()+4
            while ui.companion_worker.queue.unfinished_tasks and time.monotonic()<deadline:
                time.sleep(.01)
            self.assertFalse(ui.companion_worker.queue.unfinished_tasks)
            ui.poll()
            self.root.update_idletasks()
            self.assertEqual(ui.translations[0]["translation"],"这是虚构的测试。")
            self.assertEqual(ui.card_view.nodes[0]["translation_box"].winfo_manager(),"pack")
            self.assertIn("这是虚构", (folder/"translation_zh.txt").read_text(encoding="utf-8"))
            with patch.object(app,"copy_text",return_value=True) as copy:
                ui.copy_translation(0)
                self.assertIn("这是虚构",copy.call_args.args[1])
            ui.session_kind="test"
            ui.events.put(("cards",[TranscriptCard(0,0,30,"Test audio.")]))
            ui.poll()
            self.assertEqual(ui.companion_worker.pending,0)

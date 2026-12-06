"""Visual transitions never delay a primary user action."""
import gc
import time
import tkinter as tk
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from lesson_scribe.controls import RoundedButton
from lesson_scribe.refresh_art import AnimatedArtwork


class MotionTests(TestCase):
    def setUp(self):
        try:
            self.root=tk.Tk()
        except tk.TclError:
            self.skipTest("Tk display not available")
        self.root.withdraw()
        self.root.configure(bg="#FFFFFF")

    def tearDown(self):
        if getattr(self,"root",None) is not None:
            self.root.destroy()
            gc.collect()

    def until(self,predicate,max_seconds=.5):
        deadline=time.monotonic()+max_seconds
        while time.monotonic()<deadline:
            self.root.update()
            if predicate():
                return
            time.sleep(.01)
        self.fail("visual transition did not finish")

    def test_hover_transition_finishes_and_click_is_immediate(self):
        call=Mock()
        button=RoundedButton(self.root,"Test",call,variant="primary")
        button._enter(None)
        self.assertIsNotNone(button._transition_job)
        self.until(lambda:button._transition_job is None)
        self.assertEqual(button._last_fill,button._palette()[0])
        button._press(None)
        button._release(SimpleNamespace(x=0,y=0))
        call.assert_called_once_with()
        button.configure(state="disabled")
        self.assertIsNone(button._transition_job)
        button.invoke()
        call.assert_called_once_with()
        button.destroy()

    def test_artwork_short_ease_out_cleans_up(self):
        image=tk.PhotoImage(master=self.root,width=20,height=20)
        art=AnimatedArtwork(self.root,{"ready":image})
        art.show("ready")
        self.assertIsNotNone(art.job)
        self.until(lambda:art.job is None)
        self.assertEqual(tuple(art.coords(art.item)),tuple(art.center))
        art.destroy()

import unittest

from lesson_scribe.transcript_guard import strong_hint_echo, suspected_hint_echo


# Synthetic, generic classroom example independent of real lessons.
TOPIC = "Astronomy and observation of the night sky"
KEYWORDS = tuple(term.strip() for term in (
    "astronomy, observation of the night sky, telescope, aperture, focal length, magnification, "
    "eyepiece, mirror, lens, light gathering, field of view, resolution, diffraction, "
    "atmosphere, seeing, transparency, stellar magnitude, constellation, star cluster, "
    "nebula, galaxy, redshift, orbit, planet, moon, ecliptic, celestial sphere, "
    "right ascension, declination, horizon, zenith, equator, parallax, distance, "
    "spectroscopy, wavelength, infrared, ultraviolet, visible light, radio waves, "
    "exposure time, image stacking, guiding, focus, calibration, dark frame, flat frame"
).split(","))


class HintEchoTests(unittest.TestCase):
    def suspect(self, text):
        return suspected_hint_echo(text, course_topic=TOPIC, course_keywords=KEYWORDS)

    def test_truncated_course_title_and_full_prompt(self):
        self.assertTrue(self.suspect("Astronomy and observation of the night."))
        self.assertTrue(self.suspect("The recording is from a classroom lecture about "
                                     + TOPIC + "."))
        self.assertFalse(suspected_hint_echo("Astronomy class.", course_topic="Astronomy class"))

    def test_verbatim_vocabulary_with_other_speech(self):
        self.assertTrue(self.suspect("Astronomy. Observation of the night sky. "
                                     + ". ".join(KEYWORDS[2:])))
        self.assertTrue(self.suspect(", ".join(KEYWORDS) + "。请看下一张图。"))
        self.assertTrue(self.suspect("Let's consider this carefully. "
                                     "Telescope, aperture, focal length, magnification, eyepiece. "
                                     + "Some words spoken at the end. " * 15))

    def test_paraphrased_vocabulary(self):
        self.assertTrue(self.suspect(
            "Astronomy involves observation of the night sky with a telescope. The aperture "
            "and focal length determine magnification with an eyepiece; a mirror or lens "
            "affects light gathering, field of view, and resolution. Diffraction and the "
            "atmosphere affect seeing and transparency. Use stellar magnitude to describe "
            "objects in a constellation, such as a star cluster, nebula, or galaxy."
        ))

    def test_normal_lecture(self):
        for text in (
            "Is that star brighter? Look at the picture and compare the two objects.",
            "Astronomy is a science. Today we will compare two pictures.",
            "A large telescope can reveal more detail if the weather is good.",
            "Do not adjust the instrument yet. First check the mirror.",
            "Telescope, aperture, focal length.",
            "The light appears dim because of the clouds.",
            "The difference between focal length and aperture is important.",
        ):
            with self.subTest(text=text):
                self.assertFalse(self.suspect(text))

    def test_empty_and_short_keyword_lists(self):
        self.assertFalse(suspected_hint_echo("", course_topic=TOPIC, course_keywords=KEYWORDS))
        self.assertFalse(suspected_hint_echo("Star cluster"))
        self.assertFalse(suspected_hint_echo("lens", course_keywords=("lens", "lens", "")))

    def test_persistent_echo_filter_keeps_short_repetitions(self):
        self.assertFalse(strong_hint_echo(TOPIC, course_topic=TOPIC, course_keywords=KEYWORDS))
        self.assertFalse(strong_hint_echo(", ".join(KEYWORDS[:5]), course_keywords=KEYWORDS))
        self.assertTrue(strong_hint_echo(", ".join(KEYWORDS), course_keywords=KEYWORDS))


if __name__ == "__main__":
    unittest.main()

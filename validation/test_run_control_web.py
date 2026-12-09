"""Static GUI contract tests; these do not execute EICrecon or detector physics."""

from html.parser import HTMLParser
from pathlib import Path
import unittest

from research_common import REPO


WEB = REPO / "calibration/web"


class MarkupAudit(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []
        self.inputs = set()
        self.disabled_buttons = []
        self._button = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.ids.append(attrs["id"])
        if tag in ("input", "select") and "name" in attrs:
            self.inputs.add(attrs["name"])
        if tag == "button" and "disabled" in attrs:
            self._button = []

    def handle_data(self, data):
        if self._button is not None:
            self._button.append(data)

    def handle_endtag(self, tag):
        if tag == "button" and self._button is not None:
            self.disabled_buttons.append("".join(self._button).strip())
            self._button = None


class RunControlWebStaticTests(unittest.TestCase):
    """Mock/static UI checks, deliberately separate from real DAQ E2E."""

    @classmethod
    def setUpClass(cls):
        cls.html = (WEB / "index.html").read_text()
        cls.javascript = (WEB / "app.js").read_text()
        cls.styles = (WEB / "styles.css").read_text()
        cls.audit = MarkupAudit()
        cls.audit.feed(cls.html)

    def test_configuration_fields_and_control_ids_are_unique(self):
        expected = {
            "run_id",
            "build",
            "bind_endpoint",
            "advertised_endpoint",
            "geometry",
            "alignment_config",
            "expected_run_number",
            "accepted_tracks",
            "expected_data_id",
            "post_eos_action",
        }
        self.assertTrue(expected.issubset(self.audit.inputs))
        self.assertEqual(len(self.audit.ids), len(set(self.audit.ids)))
        for identifier in ("start-run", "stop-run", "processed-events", "state-rail"):
            self.assertIn(identifier, self.audit.ids)
        for state in (
            "CONFIGURED", "STARTING", "RECEIVER_READY", "RUNNING", "STOPPING",
            "DRAINING", "VERIFYING", "COMPLETED", "FAILED", "INTERRUPTED",
        ):
            self.assertIn(f'data-state="{state}"', self.html)

    def test_unvalidated_continuous_and_destructive_features_are_disabled(self):
        text = " ".join(self.audit.disabled_buttons).lower()
        for feature in (
            "continuous streaming",
            "hot geometry",
            "automatic correction",
            "force stop",
        ):
            self.assertIn(feature, text)
        self.assertGreaterEqual(len(self.audit.disabled_buttons), 4)

    def test_gui_uses_documented_api_and_safe_text_insertion(self):
        self.assertIn('const API = "/api/v1"', self.javascript)
        self.assertIn("/sender-directive", self.javascript)
        self.assertIn("sender_will_send_eos: true", self.javascript)
        for action in (
            "WAIT_FOR_RECEIVER", "CONTINUE", "STOP_AT_BATCH_BOUNDARY", "RUN_CLOSED",
        ):
            self.assertIn(action, self.javascript)
        self.assertIn("event_header_podio_schema_version", self.javascript)
        self.assertIn("raw_tracker_hit_podio_schema_version", self.javascript)
        self.assertIn("start_new_session", (REPO / "calibration/run_control_api.py").read_text())
        self.assertNotIn("innerHTML", self.javascript)
        self.assertIn("textContent", self.javascript)

    def test_responsive_and_accessibility_contracts_are_present(self):
        self.assertIn("@media (max-width:", self.styles)
        self.assertIn(":focus-visible", self.styles)
        self.assertIn('aria-live="polite"', self.html)
        self.assertIn('href="#workspace"', self.html)


if __name__ == "__main__":
    unittest.main()

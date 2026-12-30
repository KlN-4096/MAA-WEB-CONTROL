"""Offline checks for responsive stylesheet contracts, not a browser layout test."""

import re
import unittest
from html.parser import HTMLParser
from pathlib import Path


WEB = Path(__file__).resolve().parents[1] / "web"
CSS = (WEB / "styles/mobile.css").read_text(encoding="utf-8")
ONE_COLUMN = "minmax(0, 1fr)"


class PageHead(HTMLParser):
    def __init__(self):
        super().__init__()
        self.styles = []
        self.viewport = ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "link" and attrs.get("rel") == "stylesheet":
            self.styles.append(attrs["href"])
        if tag == "meta" and attrs.get("name") == "viewport":
            self.viewport = attrs["content"]


def rules_at(width):
    """Read flat max-width overrides in source order, keyed by explicit selectors."""
    css = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
    parts = re.split(r"@media\s*\(max-width:\s*(\d+)px\)\s*\{", css)
    if parts[0].strip():
        raise AssertionError("Mobile overrides must not apply globally")
    rules = {}
    for limit, block in zip(parts[1::2], parts[2::2]):
        if not block.rstrip().endswith("}"):
            raise AssertionError("Unclosed media query")
        block = block.rstrip()[:-1]
        pattern = r"([^{}]+)\{([^{}]+)\}"
        if re.sub(pattern, "", block).strip():
            raise AssertionError("Unbalanced CSS rules")
        if width > int(limit):
            continue
        for selectors, body in re.findall(pattern, block):
            declarations = dict(item.strip().split(":", 1) for item in body.split(";") if item.strip())
            for selector in re.split(r",\s*(?=[.#:])", selectors):
                rules.setdefault(selector.strip(), {}).update({k: v.strip() for k, v in declarations.items()})
    return rules


class MobileLayoutTest(unittest.TestCase):
    def test_responsive_overrides_load_last_and_leave_desktop_alone(self):
        page = PageHead()
        page.feed((WEB / "index.html").read_text(encoding="utf-8"))
        self.assertIn("width=device-width", page.viewport)
        self.assertNotIn("user-scalable=no", page.viewport)
        self.assertEqual(page.styles[-1], "/styles/mobile.css")
        self.assertEqual(page.styles.count("/styles/mobile.css"), 1)
        self.assertEqual(rules_at(1120), {})
        self.assertNotIn(".windowShell.pageFit", rules_at(800))
        self.assertNotIn("height", rules_at(800)[".windowShell"])

    def test_phone_layout_stacks_all_views_and_nested_panels(self):
        for width in (320, 390, 640):
            rules = rules_at(width)
            for selector in (".maaLayout", ".toolsLayout", ".copilotLayout", ".copilotLayout.withList",
                             ".settingsViewRoot", ".copilotBody", ".stageBlock", ".planRow", ".timerGrid",
                             ".settingsSplit", ".settingsFormReplica", ".settingsFieldRow"):
                with self.subTest(width=width, selector=selector):
                    self.assertEqual(rules[selector]["grid-template-columns"], ONE_COLUMN)
            self.assertEqual(rules[".windowShell"]["height"], "100dvh")
            self.assertEqual(rules[".windowShell"]["grid-template-rows"], "auto auto minmax(0, 1fr)")
            self.assertEqual(rules[".copilotPathBox"]["grid-column"], "1 / -1")
            self.assertEqual(rules[".recruitBottom"]["flex-direction"], "column")

    def test_short_viewport_keeps_menus_and_logs_reachable(self):
        for width in (360, 800):
            rules = rules_at(width)
            self.assertEqual(rules[".content"]["overflow"], "auto")
            self.assertEqual(rules[".view.active"]["height"], "auto")
            self.assertEqual(rules[".toolsViewRoot"]["overflow"], "visible")
            self.assertEqual(rules[".toolsPanel"]["height"], "auto")
            self.assertIn("1fr", rules[".toolsTabs"]["grid-template-columns"])
            self.assertEqual(rules[".settingsSideNav"]["grid-auto-flow"], "row")
            for selector in (".taskPopupMenu", ".logList", ".copilotFilePopup", ".miniComboMenu"):
                with self.subTest(width=width, selector=selector):
                    self.assertEqual(rules[selector]["overflow"], "auto")
                    self.assertIn("vh", rules[selector]["max-height"])
            self.assertNotRegex(CSS, r"overflow(?:-x|-y)?:\s*(?:hidden|clip)")

    def test_touch_height_and_toast_controls(self):
        rules = rules_at(375)
        self.assertEqual(rules[":root"]["--control-h"], "44px")
        for selector in (".mainNav button", ".content button", ".taskPopupMenu button", ".toastClose"):
            self.assertEqual(rules[selector]["min-height"], "var(--control-h)")
        self.assertEqual(rules[".toast"]["pointer-events"], "none")
        self.assertEqual(rules[".toastClose"]["pointer-events"], "auto")

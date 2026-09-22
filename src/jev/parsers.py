"""Parse browser snapshots into an indexed candidate table.

Supported formats (auto-detected):
  * Claude built-in browser / Claude-in-Chrome `read_page`:
        `  link "Hacker News" [ref_5] href="news"`
  * Claude-in-Chrome `find` results:
        `- ref_101: link "Zip Dak" (href="/store/..") - description`
  * Playwright `browser_snapshot` YAML:
        `- link "Hacker News" [ref=e10] [cursor=pointer]:`
        `  - /url: news`
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

CLICKABLE = {"link", "button", "menuitem", "tab", "checkbox", "radio", "switch", "option", "treeitem",
             "menuitemcheckbox", "menuitemradio", "summary", "img", "image"}
TYPEABLE = {"textbox", "searchbox", "combobox", "textarea", "spinbutton", "input"}
SELECTABLE = {"combobox", "listbox", "select", "option", "radio"}
ACTION_ROLES = {"click": CLICKABLE | TYPEABLE | SELECTABLE, "type": TYPEABLE, "select": SELECTABLE}


@dataclass
class Element:
    ref: str
    role: str
    name: str = ""
    attrs: dict = field(default_factory=dict)
    context: str = ""  # nearest named ancestor, helps disambiguate "hide" x 30

    def row(self, i: int) -> str:
        bits = [f"[{i}] {self.role}"]
        if self.name:
            bits.append(f'"{self.name}"')
        for k in ("href", "url", "value", "placeholder"):
            if self.attrs.get(k):
                bits.append(f"{k}={self.attrs[k][:80]}")
        if self.context:
            bits.append(f"(in: {self.context[:60]})")
        return " ".join(bits)


_CLAUDE = re.compile(r'^(?P<indent>\s*)-?\s*(?P<role>[a-zA-Z]+)(?:\s+"(?P<name>(?:[^"\\]|\\.)*)")?\s+\[(?P<ref>ref_\d+)\](?P<rest>.*)$')
_FIND = re.compile(r'^\s*-\s*(?P<ref>ref_\d+):\s*(?P<role>[a-zA-Z]+)(?:\s+"(?P<name>(?:[^"\\]|\\.)*)")?(?P<rest>.*)$')
_PW = re.compile(r'^(?P<indent>\s*)-\s*(?P<role>[a-zA-Z]+)(?:\s+"(?P<name>(?:[^"\\]|\\.)*)")?(?P<flags>(?:\s*\[[^\]]*\])*)\s*:?\s*(?P<text>.*)$')
_ATTR = re.compile(r'(\w+)="([^"]*)"')


def detect(text: str) -> str:
    if re.search(r"\[ref=e\d+\]", text):
        return "playwright"
    if re.search(r"^\s*-\s*ref_\d+:", text, re.M):
        return "chrome-find"
    if re.search(r"\[ref_\d+\]", text):
        return "claude"
    return "unknown"


def parse(text: str) -> list[Element]:
    fmt = detect(text)
    if fmt == "claude":
        return _parse_claude(text)
    if fmt == "chrome-find":
        return _parse_find(text)
    if fmt == "playwright":
        return _parse_playwright(text)
    raise ValueError("unrecognized snapshot format (expected read_page, find, or Playwright snapshot)")


def _parse_claude(text: str) -> list[Element]:
    out, stack = [], []  # stack of (indent, name)
    for line in text.splitlines():
        m = _CLAUDE.match(line)
        if not m:
            continue
        indent = len(m["indent"])
        while stack and stack[-1][0] >= indent:
            stack.pop()
        name = (m["name"] or "").replace('\\"', '"')
        ctx = next((n for _, n in reversed(stack) if n), "")
        attrs = dict(_ATTR.findall(m["rest"] or ""))
        out.append(Element(m["ref"], m["role"].lower(), name, attrs, ctx))
        stack.append((indent, name))
    return out


def _parse_find(text: str) -> list[Element]:
    out = []
    for line in text.splitlines():
        m = _FIND.match(line)
        if m:
            rest = m["rest"] or ""
            attrs = dict(_ATTR.findall(rest))
            desc = rest.split(" - ", 1)[1].strip() if " - " in rest else ""
            out.append(Element(m["ref"], m["role"].lower(), (m["name"] or "").replace('\\"', '"'), attrs, desc))
    return out


def _parse_playwright(text: str) -> list[Element]:
    out, stack = [], []
    last: Element | None = None
    last_indent = -1
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("- /url:") and last is not None:
            last.attrs["url"] = s.split(":", 1)[1].strip()
            continue
        if s.startswith("- /placeholder:") and last is not None:
            last.attrs["placeholder"] = s.split(":", 1)[1].strip().strip('"')
            continue
        m = _PW.match(line)
        if not m:
            continue
        indent = len(m["indent"])
        while stack and stack[-1][0] >= indent:
            stack.pop()
        name = (m["name"] or "").replace('\\"', '"')
        ref = re.search(r"\[ref=(e\d+)\]", m["flags"] or "")
        if ref:
            ctx = next((n for _, n in reversed(stack) if n), "")
            attrs = {}
            text_val = (m["text"] or "").strip()
            if text_val and not name:
                name = text_val.strip('"')
            elif text_val:
                attrs["value"] = text_val.strip('"')
            last = Element(ref.group(1), m["role"].lower(), name, attrs, ctx)
            last_indent = indent
            out.append(last)
        stack.append((indent, name))
    return out


def candidates(elements: list[Element], action: str = "click") -> list[Element]:
    roles = ACTION_ROLES.get(action, ACTION_ROLES["click"])
    seen, out = set(), []
    for e in elements:
        if e.role not in roles:
            continue
        # images only count when clickable-looking (have a name)
        if e.role in ("img", "image") and not e.name:
            continue
        key = (e.role, e.name, e.attrs.get("href") or e.attrs.get("url"), e.context)
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
    return out

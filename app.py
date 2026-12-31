#!/usr/bin/env python3
"""Dela3 VPN: a fast GTK 4 / libadwaita VPN desktop app.

The Go core keeps doing the work (accounts, Mozilla tunnel, local SOCKS5/HTTP
proxy, DNS, routing). This app is a Proton VPN style desktop client on top of
the core's local control API.
"""
from __future__ import annotations

import argparse
import base64
import copy
import cairo
import datetime as dt
import os
import re
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from api import (  # noqa: E402
    IS_WINDOWS,
    ApiClient,
    ApiError,
    CoreController,
    app_root,
    fmt_bytes,
    fmt_duration,
    fmt_rate,
    resource_dir,
)
from journey import JourneyView  # noqa: E402
import place as place_mod  # noqa: E402
from sounds import Prefs, Sounds  # noqa: E402
from tray import create_tray  # noqa: E402
import updater  # noqa: E402

APP_NAME = "Dela3 VPN"
APP_VERSION = "1.0.0"
APP_ICON_NAME = "io.github.dela3.Dela3Vpn"
CHECK_EVERY = 6 * 3600.0
TUN_INSTALLABLE_CODES = ("missing", "not_running", "outdated")


def tun_error_text(tun) -> str:
    """A short, human reason for a whole-computer tunnel that is not running."""
    code = (tun or {}).get("code") or ""
    return {
        "missing": "Whole-computer mode needs its system service installed",
        "not_running": "The whole-computer service is not answering",
        "outdated": "The whole-computer service needs an update",
        "app_outdated": "The whole-computer service is newer than this app",
        "busy": "Another copy of the whole-computer service is already running",
        "no_driver": "The system has no TUN driver available right now",
        "lost": "The whole-computer tunnel stopped unexpectedly",
    }.get(code, "The whole-computer tunnel could not start")


def compact_bytes(n) -> str:
    """Bytes without the space before the unit, for tight stat columns."""
    return fmt_bytes(n).replace(" ", "")


# -- location sorting ------------------------------------------------------
LOCATION_SORTS = [
    ("ping", "Lowest ping", "network-wireless-symbolic"),
    ("name", "Name (A-Z)", "view-sort-ascending-symbolic"),
    ("default", "Default order", "view-list-symbolic"),
]
LOCATION_SORT_LABELS = {key: label for key, label, _icon in LOCATION_SORTS}


def location_sort_mode(value) -> str:
    return value if value in LOCATION_SORT_LABELS else "ping"


def sort_locations(locations, mode: str):
    """Return locations in display order.

    ping:    Automatic/Recommended pinned first, then measured delays with
             the lowest on top (ties keep server order), then locations that
             have not been measured yet
    name:    Automatic/Recommended first, then A-Z by country name
    default: the order the core sent them in
    """
    items = list(locations or [])
    mode = location_sort_mode(mode)

    def is_rec(loc):
        return bool(loc.get("recommended")) or (loc.get("code") or "").upper() == "REC"

    if mode == "ping":
        def key(pair):
            idx, loc = pair
            # Automatic (Recommended) stays pinned above the countries; the
            # countries themselves put the lowest delay on top, and countries
            # without a measurement yet follow in the core's order.
            if is_rec(loc):
                return (0, 0, idx, 0)
            ping = loc.get("ping_ms")
            try:
                ping = int(ping) if ping is not None else None
            except (TypeError, ValueError):
                ping = None
            if ping is not None and ping > 0:
                return (1, ping, idx, 0)
            return (2, 0, idx, 0)
        return [loc for _i, loc in sorted(enumerate(items), key=key)]
    if mode == "name":
        def key(pair):
            idx, loc = pair
            if is_rec(loc):
                return (0, "", idx)
            name = (loc.get("name") or loc.get("code") or "").casefold()
            return (1, name, idx)
        return [loc for _i, loc in sorted(enumerate(items), key=key)]
    return items


class SortMenuButton(Gtk.MenuButton):
    """Small sort icon button with a popover to pick the location order."""

    def __init__(self, mode: str, on_change, tooltip_prefix: str = "Sort locations"):
        super().__init__(icon_name="view-sort-descending-symbolic",
                         tooltip_text=tooltip_prefix, css_classes=["flat", "sort-btn"])
        self._on_change = on_change
        self._mode = location_sort_mode(mode)
        self._prefix = tooltip_prefix
        self._checks = {}
        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(6)
        box.set_margin_end(6)
        for key, label, icon_name in LOCATION_SORTS:
            btn = Gtk.Button(css_classes=["flat", "sort-option"])
            content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            icon = Gtk.Image.new_from_icon_name(icon_name)
            icon.set_pixel_size(14)
            lbl = Gtk.Label(label=label, halign=Gtk.Align.START, hexpand=True, xalign=0.0)
            check = Gtk.Image.new_from_icon_name("object-select-symbolic")
            check.add_css_class("accent")
            check.set_visible(key == self._mode)
            content.append(icon)
            content.append(lbl)
            content.append(check)
            btn.set_child(content)
            btn.connect("clicked", self._choose, key)
            box.append(btn)
            self._checks[key] = check
        pop.set_child(box)
        self.set_popover(pop)
        self._update_tooltip()

    def get_mode(self) -> str:
        return self._mode

    def set_mode(self, mode: str):
        self._mode = location_sort_mode(mode)
        for key, check in self._checks.items():
            check.set_visible(key == self._mode)
        self._update_tooltip()

    def _update_tooltip(self):
        self.set_tooltip_text(f"{self._prefix}: {LOCATION_SORT_LABELS[self._mode]}")

    def _choose(self, _btn, mode: str):
        self.set_mode(mode)
        pop = self.get_popover()
        if pop is not None:
            pop.popdown()
        if callable(self._on_change):
            self._on_change(mode)


NAV_ITEMS = [
    ("home", "Home", "go-home-symbolic"),
    ("locations", "Locations", "mark-location-symbolic"),
    ("accounts", "Accounts", "avatar-default-symbolic"),
    ("settings", "Settings", "emblem-system-symbolic"),
    ("logs", "Logs", "utilities-terminal-symbolic"),
    ("about", "About", "help-about-symbolic"),
]


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
FLAGS_DIR = resource_dir() / "flags"
_FLAG_TEXTURES: dict[str, Gdk.Texture | None] = {}
_FLAG_FALLBACK_ICON = {"REC": "mark-location-symbolic", "WARP": "network-vpn-symbolic"}


def flag_texture(code: str):
    code = (code or "").strip().lower()
    if len(code) != 2 or not code.isalpha():
        return None
    if code not in _FLAG_TEXTURES:
        path = FLAGS_DIR / f"{code}.png"
        tex = None
        if path.is_file():
            try:
                tex = Gdk.Texture.new_from_filename(str(path))
            except Exception:
                tex = None
        _FLAG_TEXTURES[code] = tex
    return _FLAG_TEXTURES[code]


def flag_widget(code: str, width: int = 24, height: int = 18):
    """A crisp rounded flag image from the bundled flag pack."""
    code = (code or "").strip().upper()
    tex = flag_texture(code)
    if tex is not None:
        pic = Gtk.Picture.new_for_paintable(tex)
        pic.set_content_fit(Gtk.ContentFit.CONTAIN)
        pic.set_can_shrink(True)
        pic.set_size_request(width, height)
        pic.set_halign(Gtk.Align.CENTER)
        pic.set_valign(Gtk.Align.CENTER)
        pic.add_css_class("flag-img")
        return pic
    icon_name = _FLAG_FALLBACK_ICON.get(code, "mark-location-symbolic")
    box = Gtk.Box(css_classes=["flag-fallback"])
    box.set_size_request(width, height)
    box.set_halign(Gtk.Align.CENTER)
    box.set_valign(Gtk.Align.CENTER)
    img = Gtk.Image.new_from_icon_name(icon_name)
    img.set_pixel_size(max(10, int(min(width, height) * 0.62)))
    box.append(img)
    return box


def set_flag(box: Gtk.Box, code: str, width: int = 44, height: int = 33):
    child = box.get_first_child()
    while child is not None:
        nxt = child.get_next_sibling()
        box.remove(child)
        child = nxt
    box.append(flag_widget(code, width, height))


def parse_time(value: str):
    if not value:
        return None
    try:
        v = re.sub(r"\.(\d{6})\d+", r".\1", value.strip()).replace("Z", "+00:00")
        return dt.datetime.fromisoformat(v)
    except Exception:
        return None


def seconds_since(value: str) -> float:
    parsed = parse_time(value)
    if not parsed:
        return 0.0
    now = dt.datetime.now(parsed.tzinfo or dt.timezone.utc)
    return max(0.0, (now - parsed).total_seconds())


def ui_call(fn, arg=None):
    def wrapper():
        try:
            fn(arg)
        except Exception:
            traceback.print_exc()
        return False

    GLib.idle_add(wrapper)


def clear_box(box):
    child = box.get_first_child()
    while child is not None:
        nxt = child.get_next_sibling()
        box.remove(child)
        child = nxt


def page_header(title: str) -> Adw.HeaderBar:
    header = Adw.HeaderBar()
    header.set_decoration_layout(":minimize,maximize,close")
    header.add_css_class("page-header")
    header.set_title_widget(Gtk.Label(label=title, css_classes=["page-title"]))
    return header


def icon_text_button(label: str, icon_name: str | None = None, css_classes=None, tooltip: str | None = None):
    """A button with an icon and a text label side by side (both visible)."""
    btn = Gtk.Button(css_classes=list(css_classes or []))
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8,
                  halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
    if icon_name:
        box.append(Gtk.Image.new_from_icon_name(icon_name))
    text = Gtk.Label(label=label)
    box.append(text)
    btn.set_child(box)
    if tooltip:
        btn.set_tooltip_text(tooltip)
    return btn, text


# --------------------------------------------------------------------------
# Home page
# --------------------------------------------------------------------------
class SpeedGraph(Gtk.DrawingArea):
    """Small live speed chart: a smooth lavender wave with a gradient fill."""

    def __init__(self):
        super().__init__()
        self.set_hexpand(True)
        self.set_size_request(140, 50)
        self.set_valign(Gtk.Align.CENTER)
        self.samples: list[tuple[float, float]] = []
        self.set_draw_func(self._draw)

    def set_samples(self, samples):
        self.samples = list(samples)
        self.queue_draw()

    def _draw(self, _area, cr, width, height):
        w, h = float(width), float(height)
        if w < 10.0 or h < 10.0:
            return
        top, bottom = 5.0, h - 5.0
        # Faint horizontal grid.
        cr.set_line_width(1.0)
        for i in range(4):
            y = top + (bottom - top) * i / 3.0
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.05 if i < 3 else 0.09)
            cr.move_to(0.0, round(y) + 0.5)
            cr.line_to(w, round(y) + 0.5)
            cr.stroke()
        data = [float(d) + float(u) for d, u in self.samples[-60:]]
        n = 60
        if len(data) < 2:
            return
        peak = max(data + [2048.0])

        def xs(i):
            return w - (len(data) - 1 - i) / float(n - 1) * w

        def ys(v):
            return bottom - (max(0.0, v) / peak) * (bottom - top)

        def clamp_y(v):
            return max(top, min(bottom, v))

        pts = [(xs(i), ys(v)) for i, v in enumerate(data)]

        # Smooth Catmull-Rom curve through the samples as cubic Beziers.
        def curve_path(close_bottom):
            cr.new_path()
            if close_bottom:
                cr.move_to(pts[0][0], bottom)
                cr.line_to(pts[0][0], pts[0][1])
            else:
                cr.move_to(pts[0][0], pts[0][1])
            last = len(pts) - 1
            for i in range(last):
                p0 = pts[i - 1] if i > 0 else pts[i]
                p1 = pts[i]
                p2 = pts[i + 1]
                p3 = pts[i + 2] if i + 2 <= last else pts[i + 1]
                c1x = p1[0] + (p2[0] - p0[0]) / 6.0
                c1y = clamp_y(p1[1] + (p2[1] - p0[1]) / 6.0)
                c2x = p2[0] - (p3[0] - p1[0]) / 6.0
                c2y = clamp_y(p2[1] - (p3[1] - p1[1]) / 6.0)
                cr.curve_to(c1x, c1y, c2x, c2y, p2[0], p2[1])
            if close_bottom:
                cr.line_to(pts[-1][0], bottom)
                cr.close_path()

        cr.save()
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        # Gradient fill under the wave.
        curve_path(True)
        y_hi = min(y for _x, y in pts)
        fill = cairo.LinearGradient(0.0, y_hi, 0.0, bottom)
        fill.add_color_stop_rgba(0.0, 0.50, 0.40, 1.0, 0.52)
        fill.add_color_stop_rgba(0.55, 0.42, 0.32, 0.95, 0.22)
        fill.add_color_stop_rgba(1.0, 0.36, 0.28, 0.85, 0.02)
        cr.set_source(fill)
        cr.fill()
        # Soft glow under the line.
        curve_path(False)
        cr.set_source_rgba(0.50, 0.40, 1.0, 0.20)
        cr.set_line_width(6.0)
        cr.stroke()
        # Bright lavender line.
        curve_path(False)
        line = cairo.LinearGradient(pts[0][0], 0.0, pts[-1][0], 0.0)
        line.add_color_stop_rgb(0.0, 0.58, 0.49, 1.0)
        line.add_color_stop_rgb(1.0, 0.77, 0.70, 1.0)
        cr.set_source(line)
        cr.set_line_width(2.0)
        cr.stroke()
        cr.restore()


class HomePage:
    def __init__(self, app):
        self.app = app
        self.banner_action = None
        self._state = None
        self._spinner_on = False
        self._locations = []
        self._loc_rows = {}
        self._loc_busy = False
        self._visible = True
        self._zoom_scale = 1.0
        self._speed_hist = deque(maxlen=60)
        # Live ping: one lightweight core delay probe every PING_EVERY seconds
        # while the home page shows a connected session (never faster than
        # PING_MIN_GAP, and only while the page is visible).
        self._ping_busy = False
        self._ping_last = 0.0

        self.toolbar = Adw.ToolbarView()
        self.toolbar.add_css_class("home-toolbar")
        header = Adw.HeaderBar()
        header.set_decoration_layout(":minimize,maximize,close")
        header.add_css_class("home-header")
        header.set_title_widget(Gtk.Label(label="Dela3 VPN", css_classes=["topbar-title"]))
        self.toolbar.add_top_bar(header)

        self.banner = Adw.Banner(revealed=False)
        self.banner.connect("button-clicked", self._on_banner_action)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0, hexpand=True, vexpand=True)
        content.append(self.banner)
        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0, hexpand=True, vexpand=True)
        body.append(self._build_panel())
        body.append(self._build_map())
        content.append(body)
        self.toolbar.set_content(content)
        self.widget = self.toolbar

        self.zoom_reset_btn.set_sensitive(False)
        self._rebuild_locations()
        self._sync_connect_button("unknown")

    # -- construction ----------------------------------------------------
    def _build_panel(self):
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, width_request=226, css_classes=["panel"])
        top = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        top.set_margin_top(14)
        top.set_margin_start(14)
        top.set_margin_end(14)
        top.set_margin_bottom(8)

        status = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.side_title = Gtk.Label(label="You are not protected!", css_classes=["protect-title"],
                                    halign=Gtk.Align.START, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        self.side_sub = Gtk.Label(label="", css_classes=["protect-sub"], halign=Gtk.Align.START,
                                  ellipsize=Pango.EllipsizeMode.END)
        status.append(self.side_title)
        status.append(self.side_sub)
        top.append(status)

        self.connect_btn = Gtk.Button(css_classes=["quick-connect"])
        self.connect_btn.connect("clicked", self._on_connect_clicked)
        self.connect_icon = Gtk.Image.new_from_icon_name("network-vpn-symbolic")
        self.connect_icon.set_pixel_size(17)
        self.connect_spinner = Gtk.Spinner()
        self.connect_spinner.set_size_request(17, 17)
        self.connect_spinner.set_visible(False)
        self.connect_label = Gtk.Label(label="Quick Connect")
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8,
                          halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        btn_box.append(self.connect_icon)
        btn_box.append(self.connect_spinner)
        btn_box.append(self.connect_label)
        self.connect_btn.set_child(btn_box)
        top.append(self.connect_btn)
        panel.append(top)

        search_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6,
                             css_classes=["search-row"])
        search_row.set_margin_start(12)
        search_row.set_margin_end(12)
        search_row.set_margin_top(4)
        search_row.set_margin_bottom(4)
        self.search = Gtk.SearchEntry(placeholder_text="Search countries", hexpand=True)
        self.search.add_css_class("panel-search")
        self.search.connect("search-changed", lambda *_: self._rebuild_locations())
        search_row.append(self.search)
        self.sort_btn = SortMenuButton(location_sort_mode(self.app.prefs.get("location_sort")),
                                       self._on_sort_changed)
        search_row.append(self.sort_btn)
        panel.append(search_row)

        scrolled = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.add_css_class("panel-scroll")
        self.loc_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["loc-list"])
        self.loc_list.set_activate_on_single_click(True)
        self.loc_list.connect("row-activated", self._on_loc_activated)
        scrolled.set_child(self.loc_list)
        panel.append(scrolled)

        footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, css_classes=["panel-footer"])
        footer.set_margin_top(6)
        footer.set_margin_bottom(10)
        footer.set_margin_start(12)
        footer.set_margin_end(12)
        acct = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
        acct_icon = Gtk.Image.new_from_icon_name("avatar-default-symbolic")
        acct_icon.set_pixel_size(14)
        acct_icon.add_css_class("dim")
        self.side_account = Gtk.Label(label="", css_classes=["account-line"], halign=Gtk.Align.START,
                                      hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        self.acct_sub = Gtk.Label(label="", css_classes=["acct-sub"], halign=Gtk.Align.END)
        acct.append(acct_icon)
        acct.append(self.side_account)
        acct.append(self.acct_sub)
        quick = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4, homogeneous=True)
        self.test_btn = self._quick_button("network-wireless-symbolic", "Test connection", self._on_test)
        self.restart_btn = self._quick_button("view-refresh-symbolic", "Reconnect", self._on_restart)
        for btn in (self.test_btn, self.restart_btn):
            quick.append(btn)
        footer.append(acct)
        footer.append(quick)
        panel.append(footer)
        return panel

    def _build_map(self):
        overlay = Gtk.Overlay(hexpand=True, vexpand=True, css_classes=["map-area"])
        overlay.set_overflow(Gtk.Overflow.HIDDEN)
        self.journey = JourneyView()
        self.journey.on_marker_clicked = self._on_map_marker_clicked
        self.journey.on_zoom_changed = self._on_journey_zoom
        overlay.set_child(self.journey)

        self.state_tab = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6,
                                 halign=Gtk.Align.CENTER, valign=Gtk.Align.START,
                                 css_classes=["state-tab", "off"])
        self.state_tab_icon = Gtk.Image.new_from_icon_name("network-vpn-symbolic")
        self.state_tab_icon.set_pixel_size(13)
        self.state_tab_label = Gtk.Label(label="DISCONNECTED")
        self.state_tab.append(self.state_tab_icon)
        self.state_tab.append(self.state_tab_label)
        overlay.add_overlay(self.state_tab)
        overlay.set_measure_overlay(self.state_tab, False)
        overlay.set_clip_overlay(self.state_tab, True)

        tools = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2,
                        halign=Gtk.Align.END, valign=Gtk.Align.START, css_classes=["map-tools"])
        tools.set_margin_top(8)
        tools.set_margin_end(10)
        self.zoom_out_btn = Gtk.Button(label="−", tooltip_text="Zoom out",
                                       css_classes=["map-tool-btn"])
        self.zoom_out_btn.connect("clicked", lambda *_: self._zoom_by(-0.15))
        self.zoom_reset_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Reset view",
                                         css_classes=["map-tool-btn"])
        self.zoom_reset_btn.connect("clicked", lambda *_: self._reset_zoom())
        self.zoom_in_btn = Gtk.Button(label="+", tooltip_text="Zoom in",
                                      css_classes=["map-tool-btn"])
        self.zoom_in_btn.connect("clicked", lambda *_: self._zoom_by(0.15))
        for b in (self.zoom_out_btn, self.zoom_reset_btn, self.zoom_in_btn):
            tools.append(b)
        overlay.add_overlay(tools)
        overlay.set_measure_overlay(tools, False)
        overlay.set_clip_overlay(tools, True)

        bottom = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                         valign=Gtk.Align.END, halign=Gtk.Align.FILL, hexpand=True)
        bottom.set_margin_bottom(12)
        bottom.set_margin_start(14)
        bottom.set_margin_end(14)

        card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, css_classes=["conn-card"])
        self.conn_flag = Gtk.Box(css_classes=["conn-flag"], valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
        self.conn_flag.set_size_request(44, 33)
        set_flag(self.conn_flag, "")
        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, valign=Gtk.Align.CENTER, hexpand=True)
        self.conn_title = Gtk.Label(label="Not connected", css_classes=["conn-title"], halign=Gtk.Align.START,
                                    ellipsize=Pango.EllipsizeMode.END)
        self.conn_sub = Gtk.Label(label="", css_classes=["conn-sub"], halign=Gtk.Align.START,
                                  ellipsize=Pango.EllipsizeMode.END)
        info.append(self.conn_title)
        info.append(self.conn_sub)

        card.append(self.conn_flag)
        card.append(info)
        bottom.append(card)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=18, hexpand=True,
                         css_classes=["traffic-footer"])
        grid = Gtk.Grid(column_spacing=10, row_spacing=3, valign=Gtk.Align.CENTER, halign=Gtk.Align.START)

        def traffic_row(r, title):
            cap = Gtk.Label(label=title, halign=Gtk.Align.START, valign=Gtk.Align.CENTER,
                            css_classes=["traffic-label"])
            val = Gtk.Label(label="-", halign=Gtk.Align.START, valign=Gtk.Align.CENTER,
                            css_classes=["traffic-value"], width_chars=7, xalign=0.0)
            sub = Gtk.Label(label="-", halign=Gtk.Align.START, valign=Gtk.Align.CENTER,
                            css_classes=["traffic-sub"], ellipsize=Pango.EllipsizeMode.END,
                            max_width_chars=18, xalign=0.0)
            grid.attach(cap, 0, r, 1, 1)
            grid.attach(val, 1, r, 1, 1)
            grid.attach(sub, 2, r, 1, 1)
            return val, sub

        self.card_session_v, self.card_session_s = traffic_row(0, "Session")
        self.card_down_v, self.card_down_s = traffic_row(1, "Download")
        self.card_up_v, self.card_up_s = traffic_row(2, "Upload")
        self.card_test_v, self.card_test_s = traffic_row(3, "Ping")
        self.card_session_col = self.card_session_s
        self.card_down_col = self.card_down_v
        self.card_up_col = self.card_up_v
        self.card_test_col = self.card_test_v
        self.card_down_v.add_css_class("traffic-down")
        self.card_up_v.add_css_class("traffic-up")
        self.last_test = self.card_test_v
        footer.append(grid)

        graph_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True,
                            valign=Gtk.Align.CENTER)
        graph_cap = Gtk.Label(label="LIVE SPEED", halign=Gtk.Align.END,
                              css_classes=["traffic-graph-cap"])
        self.speed_graph = SpeedGraph()
        graph_box.append(graph_cap)
        graph_box.append(self.speed_graph)
        footer.append(graph_box)
        bottom.append(footer)

        overlay.add_overlay(bottom)
        overlay.set_measure_overlay(bottom, False)
        overlay.set_clip_overlay(bottom, True)
        return overlay

    def _quick_button(self, icon_name, tooltip, handler):
        btn = Gtk.Button(icon_name=icon_name, tooltip_text=tooltip, css_classes=["panel-action"])
        btn.connect("clicked", handler)
        return btn

    def set_active(self, active: bool):
        self._visible = bool(active)
        self.journey.set_active(self._visible)

    def set_place(self, place):
        self.journey.set_place(place)

    def _on_journey_zoom(self, scale):
        self._zoom_scale = round(float(scale), 3)
        self.zoom_reset_btn.set_sensitive(abs(self._zoom_scale - 1.0) > 1e-3)

    def _zoom_by(self, delta):
        self._zoom_scale = max(0.6, min(2.0, round(self._zoom_scale + delta, 2)))
        self.journey.set_zoom_scale(self._zoom_scale)
        self.zoom_reset_btn.set_sensitive(abs(self._zoom_scale - 1.0) > 1e-3)

    def _reset_zoom(self):
        self._zoom_scale = 1.0
        self.journey.set_zoom_scale(1.0)
        self.zoom_reset_btn.set_sensitive(False)

    # -- location list ---------------------------------------------------
    def _available_codes(self):
        return [(loc.get("code") or "").upper() for loc in self._locations or [] if loc.get("code")]

    def _chosen_code(self):
        return (((self.app.settings or {}).get("proxy") or {}).get("country") or "").strip().upper()

    def _is_chosen(self, code):
        c = self._chosen_code()
        code = (code or "").upper()
        if code == "REC":
            return c in ("", "REC")
        return c == code

    def _rebuild_locations(self):
        if not hasattr(self, "loc_list"):
            return
        clear_box(self.loc_list)
        self._loc_rows = {}
        needle = self.search.get_text().strip().lower()
        items = list(self._locations or [])
        if not any((l.get("code") or "").upper() == "REC" for l in items):
            items.insert(0, {"code": "REC", "name": "Recommended", "recommended": True})
        items = sort_locations(items, self.app.prefs.get("location_sort"))
        for loc in items:
            code = (loc.get("code") or "").upper()
            if not code:
                continue
            if loc.get("recommended") or code == "REC":
                name = "Recommended"
            else:
                name = loc.get("name") or code
            hay = f"{name} {code} {loc.get('city') or ''} {loc.get('server') or ''}".lower()
            if needle and needle not in hay:
                continue
            row = Gtk.ListBoxRow()
            row.add_css_class("loc-row")
            row.code = code
            row.loc = loc
            content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=9,
                              css_classes=["loc-row-content"])
            content.append(flag_widget(code, 24, 18))
            name_lbl = Gtk.Label(label=name, halign=Gtk.Align.START, hexpand=True, css_classes=["loc-name"],
                                 ellipsize=Pango.EllipsizeMode.END)
            content.append(name_lbl)
            ping = loc.get("ping_ms")
            if ping and code != "REC" and not loc.get("recommended"):
                css = "ping-good" if ping <= 150 else ("ping-mid" if ping <= 300 else "ping-bad")
                ping_lbl = Gtk.Label(label=f"{ping} ms", css_classes=["loc-ping", css], valign=Gtk.Align.CENTER)
                content.append(ping_lbl)
            row.set_child(content)
            tip = loc.get("server") or ""
            if loc.get("recommended") or code == "REC":
                tip = "Mozilla picks the closest server"
            if tip:
                row.set_tooltip_text(tip)
            motion = Gtk.EventControllerMotion()
            motion.connect("enter", lambda _c, _x, _y, c=code: self._on_row_enter(c))
            motion.connect("leave", lambda _c, c=code: self._on_row_leave(c))
            row.add_controller(motion)
            self.loc_list.append(row)
            self._loc_rows[code] = row
        self._refresh_list_visuals()

    def _on_sort_changed(self, mode):
        self.app.prefs.set("location_sort", mode)
        self._rebuild_locations()
        loc_page = self.app._pages.get("locations")
        if loc_page is not None:
            loc_page.set_sort_mode(mode)

    def _on_row_enter(self, code):
        # Glide the map to the hovered country; Recommended keeps the selection.
        if code == "REC":
            return
        if not code or code == self.journey.dest_code:
            self.journey.set_preview("")
        else:
            self.journey.set_preview(code)

    def _on_row_leave(self, code):
        self.journey.set_preview("")

    def _refresh_list_visuals(self):
        for code, row in getattr(self, "_loc_rows", {}).items():
            if self._is_chosen(code):
                row.add_css_class("chosen")
            else:
                row.remove_css_class("chosen")

    def _on_map_marker_clicked(self, code):
        self._select_code(code)

    def _on_loc_activated(self, _listbox, row):
        self._select_code(getattr(row, "code", ""))

    def _select_code(self, code):
        if self._loc_busy or not self.app.core_ready:
            return
        code = (code or "").upper()
        if not code or self._is_chosen(code):
            return
        loc = self._find_location(code) or {}
        country = "" if code == "REC" else code
        name = "Recommended" if code == "REC" else (loc.get("name") or code)
        self._loc_busy = True
        if self.app.state_key() in ("connected", "connecting"):
            self.app.sounds.play("connect")

        def done(_res):
            self._loc_busy = False
            self.app.toast(f"Location set: {name}")
            self.app.refresh_settings()
            self.app.refresh_status()
            if self.app.state_key() == "off":
                self.app.power(True)

        def fail(exc):
            self._loc_busy = False
            self.app.toast(f"Could not change location: {getattr(exc, 'message', exc)}")

        self.app.call(lambda: self.app.api.post("/api/location", {"country": country}), done, fail)

    # -- banner ----------------------------------------------------------
    def show_banner(self, text=None, label="", action=None):
        if text:
            self.banner.set_title(text)
            self.banner.set_button_label(label or "")
            self.banner_action = action
            self.banner.set_revealed(True)
        else:
            self.banner.set_revealed(False)
            self.banner_action = None

    def _show_update_banner(self):
        """Show the update notice, unless a more urgent banner owns the strip."""
        if getattr(self, "banner_priority", False):
            return
        notice = self.app.update_banner()
        if notice:
            text, label, action = notice
            self.show_banner(text, label, action)
        else:
            self.show_banner(None)

    def refresh_banner(self):
        self._show_update_banner()

    def _on_banner_action(self, *_):
        action = self.banner_action
        if callable(action):
            action()

    # -- connect button --------------------------------------------------
    def _set_spinner(self, on: bool):
        if on == self._spinner_on:
            return
        self._spinner_on = on
        self.connect_icon.set_visible(not on)
        self.connect_spinner.set_visible(on)
        if on:
            self.connect_spinner.start()
        else:
            self.connect_spinner.stop()

    def _sync_connect_button(self, state):
        for cls in ("connected", "connecting", "error"):
            self.connect_btn.remove_css_class(cls)
        if state == "connected":
            self.connect_btn.add_css_class("connected")
            self.connect_label.set_label("Disconnect")
            self.connect_icon.set_from_icon_name("network-vpn-disconnected-symbolic")
        elif state == "connecting":
            self.connect_btn.add_css_class("connecting")
            self.connect_label.set_label("Cancel")
            self.connect_icon.set_from_icon_name("network-vpn-symbolic")
        elif state == "error":
            self.connect_btn.add_css_class("error")
            self.connect_label.set_label("Quick Connect")
            self.connect_icon.set_from_icon_name("network-vpn-symbolic")
        else:
            self.connect_label.set_label("Quick Connect")
            self.connect_icon.set_from_icon_name("network-vpn-symbolic")
        self._set_spinner(state == "connecting")

    def _on_connect_clicked(self, *_):
        state = self.app.state_key()
        if state in ("connected", "connecting"):
            self.app.power(False)
        elif state == "waiting":
            st = self.app.status or {}
            if (st.get("accounts") or {}).get("total", 0) == 0:
                self.app.toast("Add a Firefox account first")
                self.app.switch_page("accounts")
            else:
                self.app.power(True)
        else:
            self.app.power(True)

    def _on_test(self, *_):
        if not self.app.core_ready:
            return
        self.test_btn.set_sensitive(False)
        self.app.toast("Testing the connection…")

        def done(result):
            self.test_btn.set_sensitive(True)
            if isinstance(result, dict) and result.get("ok"):
                ms = result.get("total_ms")
                self.app.toast(f"Connection OK in {ms} ms" if ms else "Connection OK")
            elif isinstance(result, dict):
                self.app.toast(f"Connection test failed: {result.get('error') or 'unknown error'}")
            self.app.refresh_status()

        def fail(exc):
            self.test_btn.set_sensitive(True)
            self.app.toast(f"Connection test failed: {getattr(exc, 'message', exc)}")

        self.app.call(lambda: self.app.api.post("/api/test", {}, timeout=90), done, fail)

    def _on_restart(self, *_):
        if not self.app.core_ready:
            return
        self.app.sounds.play("connect")
        self.app.call(lambda: self.app.api.post("/api/proxy/restart", {}),
                      lambda _r: (self.app.toast("Restarting the proxy"),
                                  GLib.timeout_add(900, self._refresh_later)))
        GLib.timeout_add(400, self._refresh_later)

    def _refresh_later(self):
        self.app.refresh_status()
        return False

    # -- destination helpers ---------------------------------------------
    def _find_location(self, code):
        code = (code or "").upper()
        for item in getattr(self, "_locations", []) or []:
            if item.get("recommended") and code in ("", "REC"):
                return item
            if (item.get("code") or "").upper() == code:
                return item
        return None

    def _destination_label(self):
        return self._destination_info()["label"]

    def _destination_info(self):
        st = self.app.status or {}
        state = self.app.state_key()
        ex = (st.get("exit") or {}) if isinstance(st, dict) else {}
        proxy = (st.get("proxy") or {}) if isinstance(st, dict) else {}
        chosen = self._chosen_code()
        markers = [c for c in self._available_codes() if c != "REC"]
        fallback = "IT" if "IT" in markers else (markers[0] if markers else "")
        if chosen in ("", "REC"):
            code = (ex.get("country_code") or "").upper()
            city = ex.get("city") or ""
            country = ex.get("country_name") or ""
            if state in ("connecting", "connected") and not code:
                code = (proxy.get("country_code") or "").upper()
                city = city or proxy.get("city_name") or ""
                country = country or proxy.get("country_name") or ""
            if state in ("connecting", "connected") and code:
                place = ", ".join(x for x in (city, country) if x) or "Recommended server"
                if state == "connected":
                    sub = f"{ex.get('network')} exit" if ex.get("network") else "Encrypted exit"
                else:
                    sub = "Recommended server"
                return {"code": code, "label": place, "sub": sub}
            # Nothing chosen yet: keep the whole world in view, no fake route.
            return {"code": "REC", "label": "Recommended server",
                    "sub": "Picks the closest server when you connect"}
        if chosen == "FASTEST":
            return {"code": fallback, "label": "Fastest server", "flag": "WARP",
                    "sub": "Lowest delay right now"}
        loc = self._find_location(chosen)
        code = (loc.get("code") if loc else chosen).upper()
        name = (loc.get("name") if loc else chosen) or chosen
        sub = (loc.get("city") if loc and loc.get("city") else "") or (loc.get("server") if loc else "")
        if state == "connected" and ex.get("country_code") == code and ex.get("city"):
            sub = f"Now via {ex.get('city')}"
        return {"code": code, "label": name, "sub": sub or "Custom location"}

    def _sync_journey(self):
        state = self.app.state_key()
        st = self.app.status or {}
        st_state = (st.get("state") or {}) if isinstance(st, dict) else {}
        dest = self._destination_info()
        if state == "connected":
            jmode = "connected"
            jsub = dest["sub"]
        elif state == "connecting":
            jmode = "connecting"
            jsub = st_state.get("message") or "Opening tunnel…"
        elif state == "error":
            jmode = "error"
            jsub = "Connection failed"
        else:
            jmode = "off"
            jsub = dest["sub"]
        self.journey.set_state(jmode, dest["label"], jsub, dest["code"])
        return dest

    # -- updates ---------------------------------------------------------
    def on_status(self, status):
        state = self.app.state_key()
        st = status or {}
        st_state = st.get("state") or {}
        proxy = st.get("proxy") or {}
        exit_info = st.get("exit") or {}
        traffic = st.get("traffic") or {}
        tun = st.get("tun") or {}
        tun_mode = (st.get("system_proxy") or "") == "tun"
        tun_code = tun.get("code") or ""
        tun_failed = tun_mode and tun.get("state") == "error"
        whole_pc = tun_mode and tun.get("state") == "on"

        self._sync_connect_button(state)

        # ---- top state tab ----
        for cls in ("on", "busy", "err", "off", "warn"):
            self.state_tab.remove_css_class(cls)
        if not self.app.core_ready:
            tab_text, tab_cls, tab_icon = "SERVICE OFFLINE", "off", "network-offline-symbolic"
        elif state == "connected":
            tab_text, tab_cls, tab_icon = "CONNECTED", "on", "network-vpn-symbolic"
        elif state == "connecting":
            tab_text, tab_cls, tab_icon = "CONNECTING…", "busy", "network-vpn-symbolic"
        elif state == "error":
            tab_text, tab_cls, tab_icon = "CONNECTION FAILED", "err", "dialog-warning-symbolic"
        elif state == "waiting":
            tab_text, tab_cls, tab_icon = "NOT CONNECTED", "warn", "network-vpn-symbolic"
        else:
            tab_text, tab_cls, tab_icon = "DISCONNECTED", "off", "network-vpn-symbolic"
        if state == "connected" and whole_pc:
            tab_text = "CONNECTED · WHOLE PC"
        self.state_tab_label.set_label(tab_text)
        self.state_tab.add_css_class(tab_cls)
        self.state_tab_icon.set_from_icon_name(tab_icon)

        # ---- banner ----
        self.banner_priority = True
        if not self.app.core_ready:
            self.show_banner(self.app.core_error or "The VPN service is not reachable", "Retry", self.app.reconnect_core)
        elif state == "waiting" and (st.get("accounts") or {}).get("total", 0) == 0:
            self.show_banner(st_state.get("message") or "No account yet", "Add account",
                             lambda: self.app.switch_page("accounts"))
        elif state == "error":
            self.show_banner("Could not connect: " + str(st.get("connect_failure") or st_state.get("message") or "error"),
                             "Retry", lambda: self.app.power(True))
        elif tun_failed and state in ("connected", "connecting"):
            if tun_code in TUN_INSTALLABLE_CODES:
                self.show_banner(tun_error_text(tun), "Install", self.app.install_tun_service)
            else:
                self.show_banner(tun_error_text(tun), "", None)
        else:
            self.banner_priority = False
            self._show_update_banner()

        # ---- destination + map ----
        dest = self._sync_journey()

        # ---- connection card ----
        place = ", ".join(x for x in (exit_info.get("city"), exit_info.get("country_name")) if x)
        network = exit_info.get("network") or ""
        if state == "connected":
            self.conn_title.set_label("Connected")
            sub = place or dest["label"]
            if network and place:
                sub = f"{place} · {network}"
            if whole_pc:
                sub += " · whole PC"
            if proxy.get("sleeping_since"):
                sub += " · idle"
            self.conn_sub.set_label(sub)
            set_flag(self.conn_flag, exit_info.get("country_code") or dest["code"])
        elif state == "connecting":
            self.conn_title.set_label("Connecting…")
            self.conn_sub.set_label(st_state.get("message") or "Opening secure tunnel")
            set_flag(self.conn_flag, dest["code"])
        elif state == "error":
            self.conn_title.set_label("Connection failed")
            self.conn_sub.set_label(str(st.get("connect_failure") or st_state.get("message") or "Unknown error").replace("_", " "))
            set_flag(self.conn_flag, dest["code"])
        elif state == "waiting":
            self.conn_title.set_label("Not connected")
            self.conn_sub.set_label(st_state.get("message") or "Add a Firefox account to connect")
            set_flag(self.conn_flag, dest["code"])
        elif not self.app.core_ready:
            self.conn_title.set_label("Service offline")
            self.conn_sub.set_label(self.app.core_error or "The VPN service is not answering")
            set_flag(self.conn_flag, dest["code"])
        else:
            self.conn_title.set_label("Not connected")
            self.conn_sub.set_label(dest["label"])
            set_flag(self.conn_flag, dest["code"])

        # ---- session traffic footer ----
        transport = (proxy.get("transport") or "").upper() or "-"
        upstream = proxy.get("upstream") or ""
        down = traffic.get("down") or 0
        up = traffic.get("up") or 0
        down_rate = fmt_rate(traffic.get("down_rate"))
        up_rate = fmt_rate(traffic.get("up_rate"))
        if state == "connected" and proxy.get("started_at"):
            self.card_session_v.set_label(fmt_duration(seconds_since(proxy["started_at"])))
            extra = transport
            if network:
                extra += f", {network}"
            if proxy.get("sleeping_since"):
                extra += ", idle"
            self.card_session_s.set_label(extra)
            self.card_session_s.set_tooltip_text(f"Upstream: {upstream}" if upstream else "Mozilla tunnel")
        elif state == "connecting":
            self.card_session_v.set_label("-")
            self.card_session_s.set_label("connecting")
            self.card_session_s.set_tooltip_text("Opening the tunnel")
        else:
            self.card_session_v.set_label("-")
            self.card_session_s.set_label("-")
            self.card_session_s.set_tooltip_text(f"Upstream: {upstream}" if upstream else "Mozilla tunnel")

        self.card_down_v.set_label(f"↓ {fmt_bytes(down)}")
        self.card_down_s.set_label(down_rate if state == "connected" else "-")
        self.card_up_v.set_label(f"↑ {fmt_bytes(up)}")
        self.card_up_s.set_label(up_rate if state == "connected" else "-")
        self.card_down_v.set_tooltip_text(f"Downloaded {fmt_bytes(down)}, now {down_rate}")
        self.card_up_v.set_tooltip_text(f"Uploaded {fmt_bytes(up)}, now {up_rate}")

        if state == "connected" and not proxy.get("sleeping_since"):
            self._speed_hist.append((float(traffic.get("down_rate") or 0), float(traffic.get("up_rate") or 0)))
        else:
            self._speed_hist.append((0.0, 0.0))
        self.speed_graph.set_samples(self._speed_hist)

        self._update_ping(st, state, proxy)

        # ---- account line ----
        active = st.get("active_account") or {}
        counts = st.get("accounts") or {}
        if active:
            usage = active.get("usage") or {}
            if usage.get("unlimited"):
                self.acct_sub.set_label("Unlimited")
            elif usage.get("limit_bytes"):
                self.acct_sub.set_label(f"{fmt_bytes(usage.get('remaining_bytes'))} left")
            else:
                self.acct_sub.set_label(f"{counts.get('ready', 0)}/{counts.get('total', 0)} ready")
        else:
            self.acct_sub.set_label("")

        self._refresh_list_visuals()

    PING_EVERY = 7.0
    PING_MIN_GAP = 5.0

    def _set_ping_class(self, css: str | None):
        for name in ("ping-good", "ping-mid", "ping-bad"):
            if name == css:
                self.card_test_v.add_css_class(name)
            else:
                self.card_test_v.remove_css_class(name)

    def _update_ping(self, st, state, proxy):
        """Show a live ping and refresh it at a gentle, rate-limit-safe pace."""
        lt = st.get("last_test") or {}
        connected = state == "connected" and not proxy.get("sleeping_since")
        now = time.monotonic()
        if (connected and self._visible and not self._ping_busy
                and now - self._ping_last >= max(self.PING_EVERY, self.PING_MIN_GAP)):
            self._ping_busy = True
            self._ping_last = now

            def done(_res):
                self._ping_busy = False
                self.app.refresh_status()
                return False

            def fail(_exc):
                self._ping_busy = False
                return False

            # POST /api/delay: a single request through the tunnel, no exit-IP
            # lookup, and it never wakes a sleeping proxy.
            self.app.call(lambda: self.app.api.post("/api/delay"), done, fail)

        if lt.get("at"):
            when = (parse_time(lt.get("at")) or dt.datetime.now()).astimezone()
            if lt.get("ok"):
                ping = lt.get("response_ms")
                if not ping:
                    ping = lt.get("total_ms")
                try:
                    ping = int(ping)
                except (TypeError, ValueError):
                    ping = None
                if ping is not None:
                    self.card_test_v.set_label(f"{ping} ms")
                    css = "ping-good" if ping <= 150 else ("ping-mid" if ping <= 300 else "ping-bad")
                    self._set_ping_class(css)
                    city = lt.get("exit_city") or ""
                    self.card_test_s.set_label(city or when.strftime("%H:%M"))
                    self.card_test_v.set_tooltip_text(
                        f"Ping through the VPN at {when.strftime('%H:%M:%S')}" + (f" via {city}" if city else ""))
                else:
                    self.card_test_v.set_label("-")
                    self.card_test_s.set_label("measuring…")
                    self._set_ping_class(None)
                    self.card_test_v.set_tooltip_text("Measuring ping")
            else:
                self.card_test_v.set_label("Failed")
                self.card_test_s.set_label(when.strftime("%H:%M"))
                self._set_ping_class("ping-bad")
                self.card_test_v.set_tooltip_text(f"Ping failed at {when.strftime('%H:%M')}")
        else:
            self.card_test_v.set_label("-")
            self._set_ping_class(None)
            self.card_test_s.set_label("measuring…" if connected else "not connected")
            self.card_test_v.set_tooltip_text("No ping yet")

    def on_settings(self, cfg):
        self._refresh_list_visuals()
        if self.app.status is not None:
            self._sync_journey()

    def on_locations(self, locations):
        self._locations = locations or []
        codes = [c for c in self._available_codes() if c != "REC"]
        names = {}
        for item in self._locations or []:
            c = (item.get("code") or "").upper()
            if c and c != "REC":
                names[c] = item.get("name") or c
        self.journey.set_markers(codes, names)
        self._rebuild_locations()
        if self.app.status is not None:
            self._sync_journey()


# --------------------------------------------------------------------------
# Locations page
# --------------------------------------------------------------------------
class LocationsPage:
    def __init__(self, app):
        self.app = app
        self.locations = []
        self.busy = False
        self.chosen = ""

        self.toolbar = Adw.ToolbarView()
        header = page_header("Locations")
        self.ping_btn, self.ping_label = icon_text_button("Test delays", "network-wireless-symbolic",
                                                          css_classes=["flat"],
                                                          tooltip="Measure the real delay of every location")
        self.ping_btn.connect("clicked", self._on_ping_all)
        header.pack_end(self.ping_btn)
        self.toolbar.add_top_bar(header)

        scrolled = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        clamp = Adw.Clamp(maximum_size=820)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(14)
        box.set_margin_bottom(24)
        box.set_margin_start(24)
        box.set_margin_end(24)
        clamp.set_child(box)

        self.sort_mode = location_sort_mode(self.app.prefs.get("location_sort"))
        search_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6,
                             css_classes=["search-row"])
        self.search = Gtk.SearchEntry(placeholder_text="Search countries", hexpand=True)
        self.search.connect("search-changed", lambda *_: self._rebuild())
        search_row.append(self.search)
        self.sort_btn = SortMenuButton(self.sort_mode, self._on_sort_changed)
        search_row.append(self.sort_btn)
        box.append(search_row)

        self.listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["loc-list"])
        self.listbox.add_css_class("list-card")
        self.listbox.set_valign(Gtk.Align.START)
        self.listbox.connect("row-activated", self._on_row_activated)
        box.append(self.listbox)

        self.empty = Gtk.Label(label="No matching location", css_classes=["dim"])
        self.empty.set_visible(False)
        box.append(self.empty)

        scrolled.set_child(clamp)
        self.toolbar.set_content(scrolled)
        self.widget = self.toolbar

    def load(self, locations, chosen):
        self.locations = locations or []
        self.chosen = (chosen or "").strip()
        self._rebuild()

    def set_chosen(self, chosen):
        self.chosen = (chosen or "").strip()
        for code, row in getattr(self, "_rows", {}).items():
            row.check.set_visible(self._is_chosen(code))

    def set_sort_mode(self, mode):
        self.sort_mode = location_sort_mode(mode)
        self.sort_btn.set_mode(self.sort_mode)
        self._rebuild()

    def _on_sort_changed(self, mode):
        self.sort_mode = location_sort_mode(mode)
        self.app.prefs.set("location_sort", self.sort_mode)
        self._rebuild()
        home = self.app._pages.get("home")
        if home is not None:
            home.sort_btn.set_mode(self.sort_mode)
            home._rebuild_locations()

    def _is_chosen(self, code):
        c = self.chosen.upper()
        if code == "REC":
            return c in ("", "REC")
        return c == code.upper()

    def _rebuild(self):
        clear_box(self.listbox)
        self._rows = {}
        needle = self.search.get_text().strip().lower()
        shown = 0
        for loc in sort_locations(self.locations, self.sort_mode):
            code = loc.get("code", "").upper()
            name = "Automatic (Recommended)" if loc.get("recommended") or code == "REC" else (loc.get("name") or code)
            server = loc.get("server") or ""
            hay = f"{name} {code} {loc.get('city') or ''} {server}".lower()
            if needle and needle not in hay:
                continue
            shown += 1
            row = Gtk.ListBoxRow()
            row.add_css_class("loc-row")
            row.code = code
            row.loc = loc
            content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, css_classes=["loc-row-content"])
            content.append(flag_widget(code, 30, 22))
            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, hexpand=True, valign=Gtk.Align.CENTER)
            name_lbl = Gtk.Label(label=name, halign=Gtk.Align.START, css_classes=["loc-selected"],
                                 ellipsize=Pango.EllipsizeMode.END)
            sub = loc.get("city") if (loc.get("city") and loc.get("city") != name) else server
            if loc.get("recommended") or code == "REC":
                sub = "Mozilla picks the closest server"
            sub_lbl = Gtk.Label(label=sub or "", halign=Gtk.Align.START, css_classes=["card-sub", "mono" if sub == server else "dim"],
                                ellipsize=Pango.EllipsizeMode.END)
            text.append(name_lbl)
            text.append(sub_lbl)
            content.append(text)

            is_rec = bool(loc.get("recommended")) or code == "REC"
            ping = loc.get("ping_ms")
            # Automatic has no single server of its own (Mozilla picks one),
            # so a raw delay there is misleading next to the country delays.
            ping_lbl = None
            if is_rec:
                pass
            elif ping:
                css = "ping-good" if ping <= 150 else ("ping-mid" if ping <= 300 else "ping-bad")
                ping_lbl = Gtk.Label(label=f"{ping} ms", css_classes=[css], valign=Gtk.Align.CENTER)
            elif loc.get("ping_error"):
                ping_lbl = Gtk.Label(label="failed", css_classes=["ping-bad"], valign=Gtk.Align.CENTER,
                                     tooltip_text=str(loc.get("ping_error")))
            else:
                ping_lbl = Gtk.Label(label="-", css_classes=["ping-none"], valign=Gtk.Align.CENTER)
            if ping_lbl is not None:
                content.append(ping_lbl)

            check = Gtk.Image.new_from_icon_name("object-select-symbolic")
            check.add_css_class("accent")
            check.set_valign(Gtk.Align.CENTER)
            check.set_visible(self._is_chosen(code))
            content.append(check)
            row.check = check

            row.set_child(content)
            self.listbox.append(row)
            self._rows[code] = row
        self.empty.set_visible(shown == 0)

    def _on_row_activated(self, _listbox, row):
        if self.busy:
            return
        code = row.code
        country = "" if code == "REC" else code
        name = "Automatic (Recommended)" if code == "REC" else row.loc.get("name", code)
        self.busy = True
        if self.app.state_key() in ("connected", "connecting"):
            self.app.sounds.play("connect")

        def done(_res):
            self.busy = False
            self.app.toast(f"Location set: {name}")
            self.app.refresh_settings()
            self.app.refresh_status()
            st = self.app.status or {}
            if self.app.state_key() == "off":
                self.app.power(True)

        def fail(exc):
            self.busy = False
            self.app.toast(f"Could not change location: {getattr(exc, 'message', exc)}")

        self.app.call(lambda: self.app.api.post("/api/location", {"country": country}), done, fail)

    def _on_ping_all(self, *_):
        if self.busy or not self.app.core_ready:
            return
        if not self.locations:
            self.app.toast("No locations loaded yet")
            return
        codes = [loc.get("code") for loc in self.locations if loc.get("code")]
        self.busy = True
        self.ping_btn.set_sensitive(False)
        self.ping_label.set_label(f"Testing {len(codes)}…")

        def done(result):
            self.busy = False
            self.ping_btn.set_sensitive(True)
            self.ping_label.set_label("Test delays")
            answered = [l for l in (result or {}).get("locations", [])
                        if l.get("ping_ms") and not (l.get("recommended") or (l.get("code") or "").upper() == "REC")]
            if answered:
                best = min(answered, key=lambda l: l.get("ping_ms") or 0)
                self.app.toast(f"{len(answered)} of {len(codes)} answered · fastest: {best.get('name')} ({best.get('ping_ms')} ms)")
            else:
                self.app.toast("No location answered")
            self.app.refresh_locations()

        def fail(exc):
            self.busy = False
            self.ping_btn.set_sensitive(True)
            self.ping_label.set_label("Test delays")
            self.app.toast(f"Delay test failed: {getattr(exc, 'message', exc)}")

        self.app.call(lambda: self.app.api.post("/api/locations/ping", {"codes": codes}, timeout=200), done, fail)


# --------------------------------------------------------------------------
# Sign-in dialog
# --------------------------------------------------------------------------
class SignInDialog(Adw.Dialog):
    def __init__(self, app: "Dela3VpnApp", email: str = "", view: dict | None = None):
        super().__init__()
        self.app = app
        self.session_id = None
        self.step = None
        self.finished = False
        self._closing = False
        self._poll_busy = False
        self._poll_source = None
        self._active = False

        self.set_title("Add Firefox Account")
        self.add_css_class("app-dialog")
        self.set_content_width(460)
        self.set_content_height(360)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(18)
        box.set_margin_bottom(18)
        box.set_margin_start(18)
        box.set_margin_end(18)

        intro = Gtk.Label(
            label="Sign in with a Firefox Account (Mozilla). Use a burner account for this unofficial client.",
            css_classes=["dim"], wrap=True, xalign=0)
        box.append(intro)

        self.fields = Gtk.ListBox(css_classes=["boxed-list"])
        self.email_row = Adw.EntryRow(title="Email")
        self.email_row.set_text(email or "")
        self.password_row = Adw.PasswordEntryRow(title="Password")
        self.fields.append(self.email_row)
        self.fields.append(self.password_row)
        box.append(self.fields)

        self.message = Gtk.Label(label="", css_classes=["dim"], wrap=True, xalign=0)
        self.message.set_visible(False)
        box.append(self.message)

        self.captcha_pic = Gtk.Picture()
        self.captcha_pic.set_size_request(360, 110)
        self.captcha_pic.set_content_fit(Gtk.ContentFit.CONTAIN)
        self.captcha_pic.set_visible(False)
        box.append(self.captcha_pic)

        self.step_list = Gtk.ListBox(css_classes=["boxed-list"])
        self.step_row = Adw.EntryRow(title="Code")
        self.step_list.append(self.step_row)
        self.step_list.set_visible(False)
        box.append(self.step_list)

        self.error = Gtk.Label(label="", css_classes=["error-label"], wrap=True, xalign=0)
        self.error.set_visible(False)
        box.append(self.error)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.END)
        self.cancel_btn = Gtk.Button(label="Cancel", css_classes=["flat"])
        self.cancel_btn.connect("clicked", self._on_cancel)
        self.primary = Gtk.Button(label="Sign in", css_classes=["suggested-action"])
        self.primary.connect("clicked", self._on_primary)
        buttons.append(self.cancel_btn)
        buttons.append(self.primary)
        box.append(buttons)

        self.set_child(box)
        try:
            self.set_default_widget(self.primary)
        except Exception:
            pass
        self.connect("closed", self._on_closed)
        self.step_row.connect("entry-activated", lambda *_: self._on_primary())

        if view:
            self._apply_view(view)
        else:
            self.step = "initial"

    # -- state transitions ------------------------------------------------
    def _set_busy(self, busy: bool):
        self.primary.set_sensitive(not busy)
        self.email_row.set_sensitive(not busy)
        self.password_row.set_sensitive(not busy)
        self.step_row.set_sensitive(not busy)

    def _show_error(self, text: str):
        self.error.set_label(text or "")
        self.error.set_visible(bool(text))

    def _set_form(self, visible: bool):
        self.fields.set_visible(visible)

    def _apply_view(self, view: dict):
        if not view:
            return
        self.session_id = view.get("id") or self.session_id
        self.step = view.get("step") or self.step
        self._show_error(view.get("error") or "")
        msg = view.get("message") or ""
        self.message.set_label(msg)
        self.message.set_visible(bool(msg))
        self._set_busy(False)

        step = self.step
        captcha = view.get("captcha") or ""
        if step == "need_captcha" and captcha.startswith("data:"):
            try:
                data = base64.b64decode(captcha.split(",", 1)[1])
                texture = Gdk.Texture.new_from_bytes(GLib.Bytes.new(data))
                self.captcha_pic.set_paintable(texture)
                self.captcha_pic.set_visible(True)
            except Exception:
                traceback.print_exc()
                self.captcha_pic.set_visible(False)
        else:
            self.captcha_pic.set_visible(False)

        prompts = {
            "need_email_code": "Email code",
            "need_totp": "Two-factor code",
            "need_unblock_code": "Unblock code",
            "need_captcha": "Type the characters in the image",
            "need_email_link": "",
        }
        if step in prompts:
            self._set_form(False)
            self.step_row.set_text("")
            if step == "need_email_link":
                self.step_list.set_visible(False)
                self._set_form(False)
                self.primary.set_label("I confirmed the link")
            else:
                self.step_row.set_title(prompts[step])
                self.step_list.set_visible(True)
                self.step_row.grab_focus()
                self.primary.set_label("Continue")
            self._stop_poll()
        elif step == "working":
            self._set_form(False)
            self.step_list.set_visible(False)
            self.primary.set_label("Working…")
            self._set_busy(True)
            self._show_error("")
            self._start_poll()
        elif step == "done":
            self.finished = True
            self._stop_poll()
            self.close()
            self.app.on_account_added(view)
        elif step in ("failed", "cancelled"):
            self._stop_poll()
            self._set_form(True)
            self.step_list.set_visible(False)
            self.primary.set_label("Try again")
            if step == "cancelled":
                self.close()
        else:
            # initial
            self._set_form(True)
            self.step_list.set_visible(False)
            self.captcha_pic.set_visible(False)
            self.primary.set_label("Sign in")
            self.email_row.grab_focus()

    # -- actions ----------------------------------------------------------
    def _on_primary(self, *_):
        step = self.step
        if step in (None, "initial", "failed"):
            email = self.email_row.get_text().strip()
            password = self.password_row.get_text()
            if not email or not password:
                self._show_error("Enter your Firefox Account email and password.")
                return
            self._show_error("")
            self._set_busy(True)
            self._set_form(False)
            self.step = "working"
            self.message.set_label("Signing in…")
            self.message.set_visible(True)
            self.primary.set_label("Working…")

            def done(view):
                self.password_row.set_text("")
                if isinstance(view, dict) and view.get("step") == "failed":
                    # Show the initial form again so another attempt is possible.
                    self._apply_view(view)
                else:
                    self._apply_view(view or {})

            def fail(exc):
                self._set_busy(False)
                self.step = "failed"
                self._set_form(True)
                self.primary.set_label("Try again")
                self._show_error(getattr(exc, "message", str(exc)))

            self.app.call(lambda: self.app.api.post("/api/signin", {"email": email, "password": password}),
                          done, fail)
            return
        if step in ("need_email_code", "need_totp", "need_unblock_code", "need_captcha", "need_email_link"):
            value = "continue" if step == "need_email_link" else self.step_row.get_text().strip()
            if not value:
                self._show_error("Enter the code first.")
                return
            self._show_error("")
            self._set_busy(True)
            sid = self.session_id
            self.app.call(lambda: self.app.api.post(f"/api/signin/{sid}", {"value": value}),
                          lambda view: self._apply_view(view or {}),
                          lambda exc: (self._set_busy(False), self._show_error(getattr(exc, "message", str(exc)))))

    def _on_cancel(self, *_):
        self.close()

    # -- polling ----------------------------------------------------------
    def _start_poll(self):
        if self._poll_source is None:
            self._poll_source = GLib.timeout_add(900, self._poll_tick)

    def _stop_poll(self):
        if self._poll_source is not None:
            GLib.source_remove(self._poll_source)
            self._poll_source = None

    def _poll_tick(self):
        if self.finished or not self.session_id or self.step != "working":
            self._poll_source = None
            return False
        if not self._poll_busy:
            self._poll_busy = True
            sid = self.session_id

            def done(view):
                self._poll_busy = False
                if self.step == "working" and not self.finished and isinstance(view, dict):
                    self._apply_view(view)

            def fail(exc):
                self._poll_busy = False
                if getattr(exc, "status", None) == 404:
                    self._stop_poll()
                    self._apply_view({"step": "failed", "error": "The sign-in session expired. Try again."})

            self.app.call(lambda: self.app.api.get(f"/api/signin/{sid}"), done, fail)
        return True

    def _on_closed(self, *_):
        self._stop_poll()
        self._closing = True
        if self.session_id and not self.finished and self._active is not False:
            sid = self.session_id
            self.session_id = None

            def cancel():
                try:
                    self.app.api.delete(f"/api/signin/{sid}")
                except Exception:
                    pass

            threading.Thread(target=cancel, daemon=True).start()

    def present(self, parent=None):
        self._active = True
        if parent is not None:
            super().present(parent)
        else:
            super().present()


# --------------------------------------------------------------------------
# Accounts page
# --------------------------------------------------------------------------
class AccountsPage:
    def __init__(self, app):
        self.app = app
        self.accounts = []
        self.busy = False
        self._avatar_cache = {}

        self.toolbar = Adw.ToolbarView()
        header = page_header("Accounts")
        menu = Gio.Menu()
        menu.append("Export backup…", "app.backup-export")
        menu.append("Import backup…", "app.backup-import")
        menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Backup")
        self.add_btn, _ = icon_text_button("Add account", "list-add-symbolic", css_classes=["suggested-action"])
        self.add_btn.connect("clicked", lambda *_: self._open_signin())
        header.pack_end(self.add_btn)
        header.pack_end(menu_btn)
        self.toolbar.add_top_bar(header)

        scrolled = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        clamp = Adw.Clamp(maximum_size=820)
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.box.set_margin_top(14)
        self.box.set_margin_bottom(24)
        self.box.set_margin_start(24)
        self.box.set_margin_end(24)
        clamp.set_child(self.box)
        scrolled.set_child(clamp)
        self.toolbar.set_content(scrolled)
        self.widget = self.toolbar

        self.info = Gtk.Label(
            label="Accounts are tried in order. When one reaches the switch threshold, the next enabled account takes over.",
            css_classes=["card-sub"], wrap=True, xalign=0)
        self.box.append(self.info)
        self.list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.box.append(self.list_box)
        self.empty = Gtk.Label(label="No accounts yet. Click Add account to sign in with a Firefox Account.",
                               css_classes=["dim"], margin_top=24)
        self.box.append(self.empty)

    def _open_signin(self, email="", view=None):
        dlg = SignInDialog(self.app, email=email, view=view)
        dlg.present(self.app.window)

    def load(self, accounts):
        self.accounts = accounts or []
        clear_box(self.list_box)
        self.empty.set_visible(len(self.accounts) == 0)
        for acc in self.accounts:
            self.list_box.append(self._build_card(acc))

    def _build_card(self, acc):
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, css_classes=["card"])
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)

        avatar_text = (acc.get("name") or acc.get("email") or "?").strip() or "?"
        avatar = Adw.Avatar(size=44, text=avatar_text, show_initials=True,
                            valign=Gtk.Align.CENTER, halign=Gtk.Align.START)
        avatar_url = str(acc.get("avatar_url") or "")
        has_avatar = bool(acc.get("has_avatar"))
        if not avatar_url and has_avatar and acc.get("id") is not None:
            avatar_url = f"/api/accounts/{acc['id']}/avatar"
        if avatar_url and (has_avatar or acc.get("avatar_url")):
            self._load_avatar(avatar, avatar_url)

        names = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True, valign=Gtk.Align.CENTER)
        email_lbl = Gtk.Label(label=acc.get("email") or acc.get("name") or "", halign=Gtk.Align.START,
                              css_classes=["loc-selected"], ellipsize=Pango.EllipsizeMode.END)
        badges = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        if acc.get("active"):
            badges.append(Gtk.Label(label="ACTIVE", css_classes=["badge", "active"]))
        if not acc.get("enabled"):
            badges.append(Gtk.Label(label="DISABLED", css_classes=["badge", "warn"]))
        status = acc.get("status") or ""
        if status and status != "ready":
            badges.append(Gtk.Label(label=status.replace("_", " ").upper(), css_classes=["badge", "warn"]))
        names.append(email_lbl)
        names.append(badges)

        switch = Gtk.Switch(active=bool(acc.get("enabled")), valign=Gtk.Align.CENTER, tooltip_text="Enable account")
        switch.connect("state-set", self._on_enabled, acc.get("id"))
        top.append(avatar)
        top.append(names)
        top.append(switch)
        card.append(top)

        usage = acc.get("usage") or {}
        if usage.get("unlimited"):
            card.append(Gtk.Label(label="Unlimited data", halign=Gtk.Align.START, css_classes=["dim"]))
        elif usage.get("limit_bytes"):
            limit = int(usage.get("limit_bytes") or 0)
            rem = int(usage.get("remaining_bytes") or 0)
            frac = min(max(rem / limit if limit else 0.0, 0.0), 1.0)
            bar = Gtk.ProgressBar(fraction=frac, css_classes=["quota-bar"], valign=Gtk.Align.CENTER)
            bar.set_show_text(False)
            card.append(bar)
            line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            line.append(Gtk.Label(label=f"{fmt_bytes(rem)} left of {fmt_bytes(limit)}", halign=Gtk.Align.START,
                                  css_classes=["dim"], hexpand=True))
            reset_at = parse_time(usage.get("reset_at") or "")
            if reset_at:
                line.append(Gtk.Label(label=f"resets {reset_at.astimezone().strftime('%b %d')}",
                                      halign=Gtk.Align.END, css_classes=["card-sub"]))
            card.append(line)
        else:
            card.append(Gtk.Label(label="Quota not checked yet", halign=Gtk.Align.START, css_classes=["dim"]))

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, halign=Gtk.Align.END)
        if not acc.get("active"):
            use_btn = Gtk.Button(label="Use account")
            use_btn.connect("clicked", lambda *_, a=acc: self._activate(a))
            actions.append(use_btn)
        refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh quota", css_classes=["flat"])
        refresh_btn.connect("clicked", lambda *_, a=acc: self._refresh(a))
        actions.append(refresh_btn)
        relogin_btn = Gtk.Button(label="Sign in again", css_classes=["flat"])
        relogin_btn.connect("clicked", lambda *_, a=acc: self._relogin(a))
        actions.append(relogin_btn)
        remove_btn = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Remove account", css_classes=["flat"])
        remove_btn.connect("clicked", lambda *_, a=acc: self._remove(a))
        actions.append(remove_btn)
        card.append(actions)
        return card

    def _load_avatar(self, avatar, url):
        cached = self._avatar_cache.get(url)
        if cached is not None:
            try:
                avatar.set_custom_image(cached)
                return
            except Exception:
                self._avatar_cache.pop(url, None)

        def done(result):
            if avatar.get_root() is None:
                return
            try:
                _ctype, data = result
                texture = Gdk.Texture.new_from_bytes(GLib.Bytes.new(data))
            except Exception:
                return
            if avatar.get_root() is None:
                return
            if len(self._avatar_cache) >= 64:
                self._avatar_cache.clear()
            self._avatar_cache[url] = texture
            try:
                avatar.set_custom_image(texture)
            except Exception:
                pass

        def fail(_exc):
            return

        try:
            self.app.call(lambda: self.app.api.get_bytes(url, timeout=15), done, fail)
        except Exception:
            pass

    # -- actions ----------------------------------------------------------
    def _on_enabled(self, _switch, state, account_id):
        self.app.call(lambda: self.app.api.post(f"/api/accounts/{account_id}/enabled", {"enabled": bool(state)}),
                      lambda _r: self.app.on_accounts_changed(),
                      lambda exc: (self.app.toast(f"Could not change account: {getattr(exc, 'message', exc)}"),
                                   self.app.refresh_accounts()))
        return False

    def _activate(self, acc):
        self.app.call(lambda: self.app.api.post(f"/api/accounts/{acc['id']}/activate", {}),
                      lambda _r: (self.app.toast(f"Using {acc.get('email')}"), self.app.on_accounts_changed()),
                      lambda exc: self.app.toast(getattr(exc, "message", str(exc))))

    def _refresh(self, acc):
        self.app.toast("Refreshing quota…")
        self.app.call(lambda: self.app.api.post(f"/api/accounts/{acc['id']}/refresh", {}),
                      lambda _r: (self.app.refresh_accounts(), self.app.refresh_status()),
                      lambda exc: (self.app.toast(f"Quota refresh: {getattr(exc, 'message', exc)}"),
                                   self.app.refresh_accounts()))

    def _relogin(self, acc):
        def done(view):
            if isinstance(view, dict):
                self._open_signin(view=view)

        def fail(exc):
            if getattr(exc, "status", None) == 409:
                self._open_signin(email=acc.get("email", ""))
            else:
                self.app.toast(getattr(exc, "message", str(exc)))

        self.app.call(lambda: self.app.api.post("/api/signin", {"account_id": acc["id"]}), done, fail)

    def _remove(self, acc):
        def on_response(dialog, response):
            if response == "remove":
                self.app.call(lambda: self.app.api.delete(f"/api/accounts/{acc['id']}"),
                              lambda _r: (self.app.toast("Account removed"), self.app.on_accounts_changed()),
                              lambda exc: self.app.toast(getattr(exc, "message", str(exc))))

        dialog = Adw.AlertDialog(heading="Remove account?",
                                 body=f"{acc.get('email')} and its stored credentials will be removed from this computer.")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("remove", "Remove")
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_close_response("cancel")
        dialog.connect("response", on_response)
        dialog.present(self.app.window)


# --------------------------------------------------------------------------
# Settings page
# --------------------------------------------------------------------------
class SettingsPage:
    TRANSPORTS = [("HTTP/1.1", "h1"), ("HTTP/2", "h2"), ("HTTP/3 (QUIC)", "h3")]
    IP_VERSIONS = [("Automatic", "auto"), ("Dual stack", "dual"), ("IPv6 first", "ipv6_first"),
                   ("IPv4 only", "ipv4"), ("IPv6 only", "ipv6")]
    ECH_MODES = [("On (default)", "on"), ("Off", "off"), ("Require", "require")]
    HELLO_SPLITS = [("Auto", "auto"), ("Off", "off"), ("First byte", "first-byte"),
                    ("Server name (SNI)", "sni"), ("TLS record", "record")]
    REGIONS = [("Iran", "ir"), ("China", "cn"), ("Russia", "ru"), ("Afghanistan", "af"),
               ("Turkey", "tr"), ("Indonesia", "id"), ("Brazil", "br"), ("None", "")]
    WARP_MODES = [("Automatic", "auto"), ("Always", "always"), ("WARP only", "only"), ("Off", "off")]
    WARP_IPS = [("Automatic", ""), ("IPv4", "v4"), ("IPv6", "v6"), ("Both", "both")]
    WARP_WAYS = [("Automatic", ""), ("SNI", "sni"), ("Plain", "plain"),
                 ("Fragment", "fragment"), ("Fine fragment", "fragment-fine")]
    WARP_SCANS = [("Automatic", ""), ("Turbo", "turbo"), ("Balanced", "balanced"),
                  ("Thorough", "thorough"), ("Verified", "verified"), ("Ironclad", "ironclad")]
    MODE_HINTS = {
        "clear": "Only apps that use the local proxy go through the VPN. Everything else uses your normal connection.",
        "set": "Apps that follow this computer's system proxy settings go through the VPN.",
        "tun": "Every app on this computer goes through the VPN, including browsers, terminals, games and containers.",
    }

    def __init__(self, app):
        self.app = app
        self.config = None
        self.loading = False
        self._modes = None
        self._mode_sig = None
        self._mode_busy = False
        self._tun_installing = False
        self.place = place_mod.place_or_default(getattr(app, "place", None))

        self.toolbar = Adw.ToolbarView()
        header = page_header("Settings")
        self.save_btn = Gtk.Button(label="Save", css_classes=["suggested-action"])
        self.save_btn.set_sensitive(False)
        self.save_btn.connect("clicked", self._on_save)
        header.pack_end(self.save_btn)
        self.toolbar.add_top_bar(header)

        self.page = Adw.PreferencesPage()
        scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_child(self.page)
        self.toolbar.set_content(scroll)
        self.widget = self.toolbar

        # ---- Connection mode (whole-computer VPN) ----
        self.mode_group = Adw.PreferencesGroup(
            title="Connection mode",
            description="Choose how this computer reaches the internet through Dela3 VPN")
        self.mode_row = Adw.ComboRow(title="Mode")
        self.mode_row.connect("notify::selected", self._on_mode_changed)
        self.mode_group.add(self.mode_row)

        self.tun_row = Adw.ActionRow(title="Whole-computer VPN", subtitle="")
        self.tun_btn = Gtk.Button(label="Install", css_classes=["flat"], valign=Gtk.Align.CENTER)
        self.tun_btn.connect("clicked", self._on_install_tun)
        self.tun_row.add_suffix(self.tun_btn)
        self.mode_group.add(self.tun_row)
        self.page.add(self.mode_group)

        # ---- Connection ----
        conn = Adw.PreferencesGroup(title="Connection",
                                    description="How this computer reaches Mozilla's servers")
        self.transport_row, self.transport_opts = self._combo(
            "Protocol", "Tunnel between this computer and Mozilla", self.TRANSPORTS, conn)
        self.ip_row, self.ip_opts = self._combo(
            "IP version", "Address family used to reach Mozilla", self.IP_VERSIONS, conn)
        self.mtu_spin = self._spin(
            "Tunnel MTU", "VPN interface MTU (0 keeps the default)", 0, 9000, 10, conn)
        self.quic_row = Adw.SwitchRow(title="Carry QUIC",
                                      subtitle="Off blocks QUIC (UDP 443) so apps fall back to TCP")
        conn.add(self.quic_row)
        self.page.add(conn)

        # ---- Local proxy ----
        self.proxy_group = Adw.PreferencesGroup(
            title="Local proxy",
            description="Apps that use a proxy can connect through these addresses while the VPN is on")
        self.socks5_row = self._build_proxy_row("SOCKS5 proxy", "socks5")
        self.proxy_group.add(self.socks5_row)
        self.http_row = self._build_proxy_row("HTTP proxy", "http")
        self.proxy_group.add(self.http_row)
        self.proxy_user_row = Adw.EntryRow(title="Proxy username (optional)")
        self.proxy_group.add(self.proxy_user_row)
        self.proxy_pass_row = Adw.PasswordEntryRow(title="Proxy password (optional)")
        self.proxy_group.add(self.proxy_pass_row)
        self.page.add(self.proxy_group)

        # ---- DNS ----
        dns = Adw.PreferencesGroup(title="DNS",
                                   description="How the service looks up the names it connects to itself")
        self.dns_row = Adw.EntryRow(title="DNS servers (comma separated DoH URLs)")
        dns.add(self.dns_row)
        self.dns_fallback_row = Adw.SwitchRow(title="Fall back to system DNS",
                                              subtitle="Use the system resolver when every DNS server fails")
        dns.add(self.dns_fallback_row)
        self.page.add(dns)

        # ---- Routing ----
        routing = Adw.PreferencesGroup(
            title="Routing",
            description="Send chosen sites directly through your network or refuse them")
        self.routing_row = Adw.SwitchRow(title="Smart routing",
                                         subtitle="Sites of your region go direct, the rest through Mozilla")
        routing.add(self.routing_row)
        self.region_row, self.region_opts = self._combo(
            "Region", "Country whose sites and networks go directly", self.REGIONS, routing)
        self.direct_row = Adw.EntryRow(title="Direct rules (comma separated)")
        routing.add(self.direct_row)
        self.block_row = Adw.EntryRow(title="Blocked rules (comma separated)")
        routing.add(self.block_row)
        self.resolve_row = Adw.SwitchRow(title="Resolve domains for IP rules",
                                         subtitle="Look up names that no domain rule matched")
        routing.add(self.resolve_row)
        self.page.add(routing)

        # ---- Accounts ----
        acct = Adw.PreferencesGroup(title="Accounts",
                                    description="Multi-account failover settings")
        self.threshold_spin = self._spin(
            "Switch account at", "Percent of an account's quota used before the next one takes over",
            1, 100, 1, acct)
        self.page.add(acct)

        # ---- If Mozilla is blocked ----
        blocked = Adw.PreferencesGroup(
            title="If Mozilla is blocked",
            description="Fallbacks for networks that block or filter Mozilla's servers")
        self.shared_relay_row = Adw.SwitchRow(title="Shared relay fallback",
                                              subtitle="If Mozilla blocks your region, use the app's shared relays")
        blocked.add(self.shared_relay_row)
        self.api_relay_row = Adw.EntryRow(title="Personal relay URL (https://…)")
        blocked.add(self.api_relay_row)
        self.api_relay_use_row = Adw.SwitchRow(title="Use personal relay",
                                               subtitle="Send sign-in and server list requests through it")
        blocked.add(self.api_relay_use_row)
        self.ech_row, self.ech_opts = self._combo(
            "Relay ECH", "Hide the relay's name in TLS", self.ECH_MODES, blocked)
        self.page.add(blocked)

        # ---- WARP ----
        warp = Adw.PreferencesGroup(
            title="WARP",
            description="Reach Mozilla through Cloudflare WARP when its servers do not answer directly")
        self.warp_mode_row, self.warp_mode_opts = self._combo(
            "WARP mode", "When the WARP engine carries connections to Mozilla", self.WARP_MODES, warp)
        self.page.add(warp)

        warp_adv = Adw.PreferencesGroup(title="Advanced WARP",
                                        description="Leave empty for automatic choice")
        self.warp_sni_row = Adw.EntryRow(title="Server name (SNI)")
        warp_adv.add(self.warp_sni_row)
        self.warp_ip_row, self.warp_ip_opts = self._combo(
            "WARP IP version", "Addresses the gateway search tries", self.WARP_IPS, warp_adv)
        self.warp_endpoint_row = Adw.EntryRow(title="Gateway (IP:port)")
        warp_adv.add(self.warp_endpoint_row)
        self.warp_way_row, self.warp_way_opts = self._combo(
            "WARP way", "Method used to reach the gateway", self.WARP_WAYS, warp_adv)
        self.warp_scan_row, self.warp_scan_opts = self._combo(
            "Gateway search", "How the WARP engine picks a gateway", self.WARP_SCANS, warp_adv)
        self.warp_mtu_spin = self._spin(
            "WARP MTU", "Inner MTU from 576 to 1500 (0 keeps the default)", 0, 1500, 16, warp_adv)
        self.page.add(warp_adv)

        # ---- TLS fragmentation ----
        frag = Adw.PreferencesGroup(
            title="TLS fragmentation",
            description="Split the TLS ClientHello for networks that filter by server name")
        self.hello_split_row, self.hello_split_opts = self._combo(
            "ClientHello split", "How the ClientHello goes out", self.HELLO_SPLITS, frag)
        self.page.add(frag)

        # ---- Upstream proxy ----
        up = Adw.PreferencesGroup(
            title="Upstream proxy",
            description="Send connections to Mozilla through your own proxy, such as a v2ray client on this device")
        self.up_enabled_row = Adw.SwitchRow(title="Use upstream proxy",
                                            subtitle="While off, the address below stays saved but unused")
        up.add(self.up_enabled_row)
        self.up_row = Adw.EntryRow(title="Proxy address (host:port)")
        up.add(self.up_row)
        self.up_user_row = Adw.EntryRow(title="Username (optional)")
        up.add(self.up_user_row)
        self.up_pass_row = Adw.PasswordEntryRow(title="Password (optional)")
        up.add(self.up_pass_row)
        self.page.add(up)

        # ---- This app ----
        app_group = Adw.PreferencesGroup(title="This app",
                                         description="Preferences stored on this computer for the GTK client")
        self.sound_row = Adw.SwitchRow(title="Sound effects",
                                       subtitle="A soft chime when connecting and disconnecting")
        self.sound_row.set_active(bool(self.app.sounds.enabled))
        self.sound_row.connect("notify::active", self._on_sound_changed)
        app_group.add(self.sound_row)

        test_row = Adw.ActionRow(title="Test sounds", subtitle="Hear the connect and disconnect cues")
        test_btn = Gtk.Button(label="Play", css_classes=["flat"], valign=Gtk.Align.CENTER)
        test_btn.connect("clicked", lambda *_: self._on_test_sounds())
        test_row.add_suffix(test_btn)
        app_group.add(test_row)

        self.place_row = Adw.ActionRow(title="Place flag on the map",
                                       subtitle="Not set. Show the flag of your place on the map.")
        self.place_flag = Gtk.Box(css_classes=["settings-flag"], valign=Gtk.Align.CENTER)
        self.place_flag.set_size_request(26, 20)
        self.place_row.add_prefix(self.place_flag)
        self.place_btn = Gtk.Button(label="Locate", css_classes=["flat"], valign=Gtk.Align.CENTER)
        self.place_btn.connect("clicked", lambda *_: self.app.request_place())
        self.place_row.add_suffix(self.place_btn)
        app_group.add(self.place_row)
        self.page.add(app_group)

        # ---- Advanced ----
        adv = Adw.PreferencesGroup(title="Advanced", description="Other service options")
        self.idle_row = Adw.EntryRow(title="Idle sleep (e.g. 15m0s, 0s = never)")
        adv.add(self.idle_row)
        self.verbose_row = Adw.SwitchRow(title="Verbose logging",
                                         subtitle="Log every destination and debug lines")
        adv.add(self.verbose_row)
        self.page.add(adv)

        # ---- Maintenance ----
        maint = Adw.PreferencesGroup(title="Maintenance")
        reset_row = Adw.ActionRow(title="Reset connection settings",
                                  subtitle="Put protocol, DNS, routing and network settings back to defaults")
        reset_btn = Gtk.Button(label="Reset", css_classes=["destructive-action", "flat"], valign=Gtk.Align.CENTER)
        reset_btn.connect("clicked", lambda *_: self._on_reset())
        reset_row.add_suffix(reset_btn)
        maint.add(reset_row)

        folder_row = Adw.ActionRow(title="Open data folder", subtitle="Settings, accounts and logs")
        folder_btn = Gtk.Button(label="Open", css_classes=["flat"], valign=Gtk.Align.CENTER)
        folder_btn.connect("clicked", lambda *_: self.app.open_folder())
        folder_row.add_suffix(folder_btn)
        maint.add(folder_row)
        self.page.add(maint)

    # -- row builders ------------------------------------------------------
    def _combo(self, title, subtitle, options, group):
        row = Adw.ComboRow(title=title, subtitle=subtitle,
                           model=Gtk.StringList.new([x[0] for x in options]))
        group.add(row)
        return row, options

    def _spin(self, title, subtitle, lo, hi, step, group):
        row = Adw.ActionRow(title=title, subtitle=subtitle)
        spin = Gtk.SpinButton.new_with_range(lo, hi, step)
        spin.set_valign(Gtk.Align.CENTER)
        spin.set_numeric(True)
        row.add_suffix(spin)
        group.add(row)
        return spin

    # -- proxy address rows ------------------------------------------------
    def _build_proxy_row(self, title, scheme):
        row = Adw.ActionRow(title=title, subtitle=f"{scheme}://127.0.0.1:10810")
        btn = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text=f"Copy {title} address",
                         css_classes=["flat"], valign=Gtk.Align.CENTER)
        btn.connect("clicked", lambda *_: self._on_copy_proxy(scheme, title))
        row.add_suffix(btn)
        return row

    def _proxy_listen(self):
        cfg = (self.app.settings or {}).get("proxy") or {}
        return (cfg.get("listen") or ((self.app.status or {}).get("proxy") or {}).get("listen")
                or "127.0.0.1:10810")

    def _proxy_uri(self, scheme):
        cfg = (self.app.settings or {}).get("proxy") or {}
        listen = self._proxy_listen()
        user = cfg.get("username") or ""
        pwd = cfg.get("password") or ""
        auth = f"{user}:{pwd}@" if user and pwd else ""
        return f"{scheme}://{auth}{listen}"

    def _on_copy_proxy(self, scheme, title):
        uri = self._proxy_uri(scheme)
        self.app.copy_text(uri)
        self.app.toast(f"Copied {title} address")

    def _update_proxy_rows(self):
        listen = self._proxy_listen()
        cfg = (self.app.settings or {}).get("proxy") or {}
        has_auth = bool(cfg.get("username") and cfg.get("password"))
        suffix = "  (username and password included in Copy)" if has_auth else ""
        self.socks5_row.set_subtitle(f"socks5://{listen}{suffix}")
        self.http_row.set_subtitle(f"http://{listen}{suffix}")
        desc = "Apps that use a proxy can connect through these addresses while the VPN is on."
        if has_auth:
            desc += " The copy buttons include the saved username and password."
        self.proxy_group.set_description(desc)

    # -- place row -----------------------------------------------------------
    def on_place(self, place):
        place = place_mod.place_or_default(place)
        self.place = place
        code = place.get("country_code") or ""
        set_flag(self.place_flag, code, 24, 18)
        self.place_flag.set_visible(bool(code))
        if code:
            self.place_row.set_subtitle("Approximate location from your internet address")
            self.place_btn.set_label("Refresh")
        else:
            self.place_row.set_subtitle("Not set. Show the flag of your place on the map.")
            self.place_btn.set_label("Locate")

    # -- connection mode -----------------------------------------------------
    def _available_modes(self, st):
        modes = [("Proxy only", "clear")]
        if st.get("system_proxy_supported"):
            modes.append(("System proxy", "set"))
        if st.get("tun_supported"):
            modes.append(("Whole computer", "tun"))
        return modes

    def _shown_mode(self, st):
        st = st or {}
        mode = st.get("system_proxy") or ((self.config or {}).get("system_proxy") or {}).get("mode") or "clear"
        if mode == "set" and not st.get("system_proxy_supported"):
            mode = "clear"
        if mode == "tun" and not st.get("tun_supported"):
            mode = "clear"
        return mode

    def _mode_signature(self, st):
        tun = st.get("tun") or {}
        return (st.get("system_proxy") or "", bool(st.get("system_proxy_supported")),
                bool(st.get("tun_supported")), tun.get("state") or "", tun.get("code") or "",
                bool(tun.get("installed")), bool(tun.get("service_version") or ""),
                bool(st.get("connect_pending")), (st.get("state") or {}).get("phase") or "")

    def _sync_mode_row(self, force=False):
        if self._mode_busy:
            return
        st = self.app.status or {}
        sig = self._mode_signature(st)
        if not force and sig == self._mode_sig:
            return
        self._mode_sig = sig
        modes = self._available_modes(st)
        self._modes = modes
        current = self._shown_mode(st)
        self.loading = True
        try:
            self.mode_row.set_model(Gtk.StringList.new([m[0] for m in modes]))
            self._select(self.mode_row, modes, current)
            self.mode_row.set_subtitle(self.MODE_HINTS.get(current, ""))
        finally:
            self.loading = False
        self._update_tun_row(st, current)

    def _update_tun_row(self, st, mode):
        tun = st.get("tun") or {}
        if not st.get("tun_supported"):
            self.tun_row.set_title("Whole-computer VPN")
            self.tun_row.set_subtitle("Not available in this session. Close any service started outside the "
                                      "app so Dela3 VPN can host it.")
            self.tun_btn.set_visible(False)
            return
        installed = bool(tun.get("installed"))
        state = tun.get("state") or "off"
        code = tun.get("code") or ""
        phase = (st.get("state") or {}).get("phase") or ""
        self.tun_row.set_title("Whole-computer VPN")
        show_install = False
        label = "Install"
        if mode != "tun":
            if installed:
                self.tun_row.set_subtitle("System service installed. Choose Whole computer above to route "
                                          "every app through the VPN.")
            else:
                self.tun_row.set_subtitle("System service not installed yet. It is set up once when you first "
                                          "choose Whole computer mode.")
        elif state == "on":
            ver = tun.get("service_version") or ""
            self.tun_row.set_subtitle("Active: every app on this computer is inside the VPN"
                                      + (f" (service {ver})" if ver else ""))
        elif state == "starting":
            self.tun_row.set_subtitle("Starting the system service…")
        elif state == "error":
            text = tun_error_text(tun)
            detail = tun.get("message") or ""
            if code in ("failed", "lost", "busy", "no_driver") and detail:
                self.tun_row.set_subtitle(f"{text}: {detail}")
            else:
                self.tun_row.set_subtitle(text)
            if code in TUN_INSTALLABLE_CODES:
                show_install = True
                label = "Install" if code == "missing" else "Reinstall"
        elif installed:
            if phase == "off":
                self.tun_row.set_subtitle("Ready. Connect to send every app on this computer through the VPN.")
            else:
                self.tun_row.set_subtitle("Ready. The tunnel starts with the connection.")
        else:
            self.tun_row.set_subtitle("The system service is not installed yet. Install it to use "
                                      "whole-computer mode.")
            show_install = True
            label = "Install"
        self.tun_btn.set_visible(show_install)
        if show_install:
            if self._tun_installing:
                self.tun_btn.set_label("Waiting for permission…")
            else:
                self.tun_btn.set_label(label)
            self.tun_btn.set_sensitive(not self._tun_installing)
        else:
            self.tun_btn.set_sensitive(not self._tun_installing)

    def _on_mode_changed(self, row, _pspec):
        if self.loading or not self._modes:
            return
        idx = row.get_selected()
        if idx is None or idx >= len(self._modes):
            return
        mode = self._modes[idx][1]
        st = self.app.status or {}
        current = st.get("system_proxy") or "clear"
        self.mode_row.set_subtitle(self.MODE_HINTS.get(mode, ""))
        if mode == current:
            return
        self._mode_busy = True
        tun = st.get("tun") or {}
        if mode == "tun" and not tun.get("installed"):
            # First use: install the system service (asks for admin permission),
            # then switch the mode once it is in place.
            self._tun_installing = True
            self._update_tun_row(st, mode)
            self.app.install_tun_service(
                on_done=lambda: self.app.set_connection_mode(
                    "tun", on_done=self._on_mode_done, on_error=self._on_mode_error),
                on_error=self._on_tun_install_failed)
            return
        self.app.set_connection_mode(mode, on_done=self._on_mode_done, on_error=self._on_mode_error)

    def _on_mode_done(self, _mode=None):
        self._mode_busy = False
        self._mode_sig = None

    def _on_mode_error(self, _exc=None):
        self._mode_busy = False
        self._mode_sig = None
        self._sync_mode_row(force=True)

    def _on_install_tun(self, *_):
        if self._tun_installing:
            return
        self._tun_installing = True
        self.tun_btn.set_sensitive(False)
        self.tun_btn.set_label("Waiting for permission…")
        self.app.install_tun_service(on_done=self._on_tun_installed, on_error=self._on_tun_install_failed)

    def _on_tun_installed(self):
        self._tun_installing = False
        self._mode_sig = None
        self._mode_busy = False
        self.app.refresh_status()
        self.app.refresh_settings()
        self._sync_mode_row(force=True)

    def _on_tun_install_failed(self, _exc=None):
        self._tun_installing = False
        self._mode_sig = None
        self._sync_mode_row(force=True)

    # -- other rows ----------------------------------------------------------
    def _on_sound_changed(self, row, _pspec):
        active = bool(row.get_active())
        self.app.sounds.set_enabled(active)
        if active:
            self.app.sounds.play("connect")

    def _on_test_sounds(self, *_):
        self.app.sounds.set_enabled(True)
        if not self.sound_row.get_active():
            self.sound_row.set_active(True)
        self.app.sounds.play("connect")
        GLib.timeout_add(1150, self._test_disconnect_cue)

    def _test_disconnect_cue(self):
        self.app.sounds.play("disconnect")
        return False

    def _select(self, row, values, current):
        idx = 0
        for i, (_label, value) in enumerate(values):
            if value == current:
                idx = i
                break
        row.set_selected(idx)

    def _selected(self, row, values):
        idx = row.get_selected()
        if idx is None or idx >= len(values):
            return values[0][1]
        return values[idx][1]

    def _split_list(self, text):
        return [s.strip() for s in (text or "").split(",") if s.strip()]

    def load(self, response):
        self.loading = True
        try:
            self.config = copy.deepcopy((response or {}).get("config") or {})
            cfg = self.config
            proxy = cfg.get("proxy") or {}
            self._select(self.transport_row, self.transport_opts, proxy.get("transport") or "h2")
            self._select(self.ip_row, self.ip_opts, proxy.get("ip_version") or "auto")
            self.idle_row.set_text(str(proxy.get("idle_sleep") or "15m0s"))
            self.proxy_user_row.set_text(str(proxy.get("username") or ""))
            self.proxy_pass_row.set_text(str(proxy.get("password") or ""))

            tun = cfg.get("tun") or {}
            self.mtu_spin.set_value(float(tun.get("mtu") or 0))
            self.quic_row.set_active(bool(tun.get("quic")))

            dns = cfg.get("dns") or {}
            self.dns_row.set_text(", ".join(dns.get("servers") or []))
            self.dns_fallback_row.set_active(bool(dns.get("fallback_to_system", True)))

            routing = cfg.get("routing") or {}
            self.routing_row.set_active(bool(routing.get("enabled")))
            self._select(self.region_row, self.region_opts, str(routing.get("region") or ""))
            self.direct_row.set_text(", ".join(routing.get("direct") or []))
            self.block_row.set_text(", ".join(routing.get("block") or []))
            self.resolve_row.set_active(bool(routing.get("resolve_domains")))

            self.threshold_spin.set_value(float((cfg.get("accounts") or {}).get("switch_threshold_percent") or 95))

            net = cfg.get("network") or {}
            self.shared_relay_row.set_active(bool(net.get("shared_relay_enabled", True)))
            self.api_relay_row.set_text(str(net.get("api_relay") or ""))
            self.api_relay_use_row.set_active(bool(net.get("api_relay_enabled", True)))
            self._select(self.ech_row, self.ech_opts, net.get("api_relay_ech") or "on")

            mode = "only" if net.get("warp_only") else (
                "off" if not net.get("warp_enabled", True) else (
                    "always" if net.get("warp_always") else "auto"))
            self._select(self.warp_mode_row, self.warp_mode_opts, mode)
            self.warp_sni_row.set_text(str(net.get("warp_sni") or ""))
            self._select(self.warp_ip_row, self.warp_ip_opts, str(net.get("warp_ip") or ""))
            self.warp_endpoint_row.set_text(str(net.get("warp_endpoint") or ""))
            self._select(self.warp_way_row, self.warp_way_opts, str(net.get("warp_way") or ""))
            self._select(self.warp_scan_row, self.warp_scan_opts, str(net.get("warp_scan") or ""))
            self.warp_mtu_spin.set_value(float(net.get("warp_mtu") or 0))

            self._select(self.hello_split_row, self.hello_split_opts, net.get("hello_split") or "auto")

            self.up_enabled_row.set_active(bool(net.get("upstream_proxy_enabled")))
            self.up_row.set_text(str(net.get("upstream_proxy") or ""))
            self.up_user_row.set_text(str(net.get("upstream_proxy_username") or ""))
            self.up_pass_row.set_text(str(net.get("upstream_proxy_password") or ""))

            self.verbose_row.set_active(bool((cfg.get("logging") or {}).get("verbose")))
            self.save_btn.set_sensitive(True)
        finally:
            self.loading = False
        self._update_proxy_rows()
        self.on_place(getattr(self.app, "place", None))
        self._sync_mode_row(force=True)

    def on_status(self, status):
        if self.config is None:
            return
        self._sync_mode_row(force=False)

    def _on_save(self, *_):
        if self.config is None:
            return
        cfg = copy.deepcopy(self.config)
        proxy = cfg.setdefault("proxy", {})
        proxy["transport"] = self._selected(self.transport_row, self.transport_opts)
        proxy["ip_version"] = self._selected(self.ip_row, self.ip_opts)
        proxy["idle_sleep"] = self.idle_row.get_text().strip() or "15m0s"
        p_user = self.proxy_user_row.get_text().strip()
        p_pass = self.proxy_pass_row.get_text()
        if bool(p_user) != bool(p_pass):
            self.app.toast("Proxy login needs both a username and a password")
            return
        proxy["username"] = p_user
        proxy["password"] = p_pass if p_user else ""

        tun = cfg.setdefault("tun", {})
        tun["mtu"] = int(self.mtu_spin.get_value())
        tun["quic"] = bool(self.quic_row.get_active())
        tun.setdefault("programs", [])

        dns = cfg.setdefault("dns", {})
        dns["servers"] = self._split_list(self.dns_row.get_text())
        dns["fallback_to_system"] = bool(self.dns_fallback_row.get_active())

        routing = cfg.setdefault("routing", {})
        routing["enabled"] = bool(self.routing_row.get_active())
        routing["region"] = self._selected(self.region_row, self.region_opts)
        routing["direct"] = self._split_list(self.direct_row.get_text())
        routing["block"] = self._split_list(self.block_row.get_text())
        routing["resolve_domains"] = bool(self.resolve_row.get_active())

        cfg.setdefault("accounts", {})["switch_threshold_percent"] = int(self.threshold_spin.get_value())

        mode = (self._selected(self.mode_row, self._modes) if self._modes
                else self._shown_mode(self.app.status or {}))
        cfg.setdefault("system_proxy", {})["mode"] = mode
        cfg.setdefault("logging", {})["verbose"] = bool(self.verbose_row.get_active())

        net = cfg.setdefault("network", {})
        net["shared_relay_enabled"] = bool(self.shared_relay_row.get_active())
        net["api_relay"] = self.api_relay_row.get_text().strip()
        net["api_relay_enabled"] = bool(self.api_relay_use_row.get_active())
        net["api_relay_ech"] = self._selected(self.ech_row, self.ech_opts)

        wmode = self._selected(self.warp_mode_row, self.warp_mode_opts)
        net["warp_enabled"] = wmode != "off"
        net["warp_always"] = wmode == "always"
        net["warp_only"] = wmode == "only"
        net["warp_sni"] = self.warp_sni_row.get_text().strip()
        net["warp_ip"] = self._selected(self.warp_ip_row, self.warp_ip_opts)
        net["warp_endpoint"] = self.warp_endpoint_row.get_text().strip()
        net["warp_way"] = self._selected(self.warp_way_row, self.warp_way_opts)
        net["warp_scan"] = self._selected(self.warp_scan_row, self.warp_scan_opts)
        net["warp_mtu"] = int(self.warp_mtu_spin.get_value())

        net["hello_split"] = self._selected(self.hello_split_row, self.hello_split_opts)

        net["upstream_proxy_enabled"] = bool(self.up_enabled_row.get_active())
        net["upstream_proxy"] = self.up_row.get_text().strip()
        net["upstream_proxy_type"] = ""
        net["upstream_proxy_username"] = self.up_user_row.get_text().strip()
        net["upstream_proxy_password"] = self.up_pass_row.get_text()
        if bool(net["upstream_proxy_username"]) != bool(net["upstream_proxy_password"]):
            self.app.toast("Upstream proxy login needs both a username and a password")
            return

        self.save_btn.set_sensitive(False)

        def done(result):
            self.save_btn.set_sensitive(True)
            if isinstance(result, dict) and result.get("proxy_restarted"):
                self.app.toast("Saved. The proxy restarts with the new settings.")
            else:
                self.app.toast("Settings saved")
            self.app.refresh_settings()
            self.app.refresh_status()

        def fail(exc):
            self.save_btn.set_sensitive(True)
            self.app.toast(f"Could not save: {getattr(exc, 'message', exc)}")

        self.app.call(lambda: self.app.api.put("/api/settings",
                                               {"config": cfg, "dashboard_password": None}),
                      done, fail)

    def _on_reset(self, *_):
        def on_response(dialog, response):
            if response != "reset":
                return
            self.app.call(lambda: self.app.api.post("/api/settings/reset", {}),
                          lambda _r: (self.app.toast("Connection settings reset"), self.app.refresh_settings(),
                                      self.app.refresh_status()),
                          lambda exc: self.app.toast(getattr(exc, "message", str(exc))))

        dialog = Adw.AlertDialog(heading="Reset connection settings?",
                                 body="Protocol, DNS, routing, relays and network fallbacks go back to their defaults. "
                                      "Your accounts and location stay.")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("reset", "Reset")
        dialog.set_response_appearance("reset", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_close_response("cancel")
        dialog.connect("response", on_response)
        dialog.present(self.app.window)


# --------------------------------------------------------------------------
# Logs page
# --------------------------------------------------------------------------
class LogsPage:
    def __init__(self, app):
        self.app = app
        self.last_id = 0
        self.log_busy = False
        self.conn_busy = False
        self.conn_sig = None

        self.toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_decoration_layout(":minimize,maximize,close")
        header.add_css_class("page-header")
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=150)
        self.stack.add_titled(self._build_log_page(), "log", "Log")
        self.stack.add_titled(self._build_conn_page(), "connections", "Connections")
        switcher = Gtk.StackSwitcher(stack=self.stack)
        switcher.add_css_class("tab-bar")
        header.set_title_widget(switcher)

        self.clear_log_btn = Gtk.Button(icon_name="edit-clear-all-symbolic", tooltip_text="Clear view",
                                        css_classes=["flat"])
        self.clear_log_btn.connect("clicked", self._on_clear_log)
        self.clear_conn_btn = Gtk.Button(label="Clear", tooltip_text="Forget closed connections",
                                         css_classes=["flat"])
        self.clear_conn_btn.connect("clicked", self._on_clear_conn)
        header.pack_end(self.clear_log_btn)
        header.pack_end(self.clear_conn_btn)
        self.toolbar.add_top_bar(header)
        self.toolbar.set_content(self.stack)
        self.widget = self.toolbar

        self.stack.connect("notify::visible-child-name", lambda *_: self._update_visible_buttons())
        self._update_visible_buttons()
        GLib.timeout_add(1000, self._tick)

    def _build_log_page(self):
        scrolled = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.log_view = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                                     left_margin=14, right_margin=14, top_margin=10, bottom_margin=10)
        self.log_view.add_css_class("log-view")
        self.log_view.set_monospace(True)
        self.log_buf = self.log_view.get_buffer()
        self.log_buf.create_tag("time", foreground="#7e7e9c")
        self.log_buf.create_tag("INFO", foreground="#d7d7ee")
        self.log_buf.create_tag("WARN", foreground="#ffd479")
        self.log_buf.create_tag("ERROR", foreground="#ff8080")
        self.log_buf.create_tag("DEBUG", foreground="#8f8fae")
        scrolled.set_child(self.log_view)
        self.log_scroll = scrolled
        return scrolled

    def _build_conn_page(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.conn_header = Gtk.Label(label="", css_classes=["card-sub"], xalign=0, margin_top=10, margin_bottom=6,
                                     margin_start=16, margin_end=16)
        box.append(self.conn_header)
        scrolled = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.conn_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.conn_list.set_valign(Gtk.Align.START)
        scrolled.set_child(self.conn_list)
        box.append(scrolled)
        return box

    def _update_visible_buttons(self):
        name = self.stack.get_visible_child_name()
        self.clear_log_btn.set_visible(name == "log")
        self.clear_conn_btn.set_visible(name == "connections")

    def _on_clear_log(self, *_):
        self.log_buf.set_text("")

    def _on_clear_conn(self, *_):
        self.app.call(lambda: self.app.api.delete("/api/connections"),
                      lambda _r: self._fetch_connections(), None)

    def on_show(self):
        self._update_visible_buttons()
        if self.stack.get_visible_child_name() == "log":
            self._fetch_logs()
        else:
            self._fetch_connections()

    def _tick(self):
        if self.app.core_ready and self.app.current_page == "logs":
            name = self.stack.get_visible_child_name()
            if name == "log":
                self._fetch_logs()
            else:
                self._fetch_connections()
        return True

    # -- logs -------------------------------------------------------------
    def _fetch_logs(self):
        if self.log_busy:
            return
        self.log_busy = True
        after = self.last_id

        def done(result):
            self.log_busy = False
            entries = (result or {}).get("entries") or []
            if entries:
                self._append_logs(entries)

        def fail(exc):
            self.log_busy = False

        self.app.call(lambda: self.app.api.get(f"/api/logs?after={after}"), done, fail)

    def _append_logs(self, entries):
        adj = self.log_scroll.get_vadjustment()
        at_bottom = adj.get_value() + adj.get_page_size() >= adj.get_upper() - 40
        end = self.log_buf.get_end_iter()
        for entry in entries:
            try:
                eid = int(entry.get("id") or 0)
            except Exception:
                eid = 0
            if eid and eid <= self.last_id:
                continue
            if eid:
                self.last_id = max(self.last_id, eid)
            when = parse_time(entry.get("time") or "")
            stamp = when.astimezone().strftime("%H:%M:%S") if when else "--:--:--"
            level = str(entry.get("level") or "INFO").upper()
            if level not in ("INFO", "WARN", "ERROR", "DEBUG"):
                level = "INFO"
            msg = str(entry.get("message") or "")
            self.log_buf.insert_with_tags_by_name(end, stamp + "  ", "time")
            self.log_buf.insert_with_tags_by_name(end, f"{level:<5}  ", level)
            self.log_buf.insert_with_tags_by_name(end, msg + "\n", level)

        # keep the buffer bounded
        if self.log_buf.get_line_count() > 3000:
            start = self.log_buf.get_start_iter()
            cut = self.log_buf.get_iter_at_line(self.log_buf.get_line_count() - 2500)
            self.log_buf.delete(start, cut)
        if at_bottom:
            GLib.idle_add(self._scroll_logs_bottom)

    def _scroll_logs_bottom(self):
        adj = self.log_scroll.get_vadjustment()
        adj.set_value(adj.get_upper() - adj.get_page_size())
        return False

    # -- connections ------------------------------------------------------
    def _fetch_connections(self):
        if self.conn_busy:
            return
        self.conn_busy = True

        def done(result):
            self.conn_busy = False
            self._render_connections((result or {}).get("connections") or [])

        def fail(exc):
            self.conn_busy = False

        self.app.call(lambda: self.app.api.get("/api/connections"), done, fail)

    def _render_connections(self, connections):
        active = sum(1 for c in connections if not c.get("end"))
        signature = (active, tuple((c.get("id"), c.get("end"), c.get("up"), c.get("down"))
                                   for c in connections[-100:]))
        if signature == self.conn_sig:
            return
        self.conn_sig = signature
        self.conn_header.set_label(f"{active} active · last {len(connections)} connections (newest first)")
        clear_box(self.conn_list)
        for conn in reversed(connections[-100:]):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, css_classes=["conn-row"])
            route = str(conn.get("route") or "")
            route_lbl = Gtk.Label(label=route.upper() or "-", css_classes=[f"route-{route}", "mono"], width_chars=7,
                                  xalign=0)
            target = Gtk.Label(label=str(conn.get("target") or ""), css_classes=["mono"], hexpand=True, xalign=0,
                               ellipsize=Pango.EllipsizeMode.MIDDLE)
            transport = str(conn.get("transport") or "")
            sizes = f"↑ {fmt_bytes(conn.get('up'))}  ↓ {fmt_bytes(conn.get('down'))}"
            when = parse_time(conn.get("start") or "")
            stamp = when.astimezone().strftime("%H:%M:%S") if when else ""
            meta = " · ".join(x for x in (transport.upper() if transport else "", sizes, stamp) if x)
            meta_lbl = Gtk.Label(label=meta, css_classes=["card-sub"], xalign=1)
            row.append(route_lbl)
            row.append(target)
            row.append(meta_lbl)
            self.conn_list.append(row)


# --------------------------------------------------------------------------
# About page
# --------------------------------------------------------------------------
class AboutPage:
    def __init__(self, app):
        self.app = app
        self.toolbar = Adw.ToolbarView()
        self.toolbar.add_top_bar(page_header("About"))
        scrolled = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        clamp = Adw.Clamp(maximum_size=560)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        box.set_margin_top(36)
        box.set_margin_bottom(36)
        box.set_margin_start(24)
        box.set_margin_end(24)
        clamp.set_child(box)
        scrolled.set_child(clamp)
        self.toolbar.set_content(scrolled)
        self.widget = self.toolbar

        icon_path = resource_dir() / "icons" / "io.github.dela3.Dela3Vpn.png"
        if icon_path.is_file():
            icon = Gtk.Picture.new_for_filename(str(icon_path))
            icon.set_size_request(96, 96)
            icon.set_content_fit(Gtk.ContentFit.CONTAIN)
        else:
            icon = Gtk.Image.new_from_icon_name("io.github.dela3.Dela3Vpn")
            icon.set_pixel_size(96)
        icon.add_css_class("about-icon")
        box.append(icon)
        box.append(Gtk.Label(label="Dela3 VPN", css_classes=["about-title"]))
        box.append(Gtk.Label(label=f"GTK {APP_VERSION} · fast libadwaita client for Dela3 VPN",
                             css_classes=["about-sub"], wrap=True, justify=Gtk.Justification.CENTER))
        self.core_lbl = Gtk.Label(label="Service: …", css_classes=["dim"])
        self.data_lbl = Gtk.Label(label="Data: …", css_classes=["card-sub"], wrap=True, justify=Gtk.Justification.CENTER)
        box.append(self.core_lbl)
        box.append(self.data_lbl)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.CENTER, margin_top=8)
        folder = Gtk.Button(label="Data folder")
        folder.connect("clicked", lambda *_: self.app.open_folder())
        repo = Gtk.Button(label="GitHub")
        repo.connect("clicked", lambda *_: self.app.open_uri("https://github.com/dela3/dela3-vpn"))
        quit_btn = Gtk.Button(label="Quit")
        quit_btn.add_css_class("destructive-action")
        quit_btn.connect("clicked", lambda *_: self.app.quit_app())
        buttons.append(folder)
        buttons.append(repo)
        buttons.append(quit_btn)
        box.append(buttons)

        update_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, halign=Gtk.Align.FILL,
                             css_classes=["about-update"])
        self.update_lbl = Gtk.Label(label="Updates are downloaded from GitHub releases.",
                                    css_classes=["about-update-label"], wrap=True,
                                    justify=Gtk.Justification.CENTER)
        self.update_progress = Gtk.ProgressBar(visible=False, css_classes=["update-progress"])
        self.update_btn = Gtk.Button(label="Check for updates", halign=Gtk.Align.CENTER)
        self.update_btn.add_css_class("pill")
        self.update_btn.connect("clicked", lambda *_: self.app.on_update_button())
        update_box.append(self.update_lbl)
        update_box.append(self.update_progress)
        update_box.append(self.update_btn)
        box.append(update_box)

        self.tray_lbl = Gtk.Label(label="Closing the window keeps Dela3 VPN running in the system tray.",
                                  css_classes=["card-sub"], wrap=True, justify=Gtk.Justification.CENTER)
        box.append(self.tray_lbl)

        disclaimer = Gtk.Label(
            label="Unofficial project. Not made, owned, sponsored or endorsed by Mozilla. "
                  "It signs in with your own Firefox Account; Mozilla's terms, quota and availability apply. "
                  "The proxy stays at 127.0.0.1:10810 (SOCKS5 and HTTP).",
            css_classes=["card-sub"], wrap=True, justify=Gtk.Justification.CENTER, margin_top=16)
        box.append(disclaimer)

    def set_update(self, text: str, button_label: str | None = None, sensitive: bool = True,
                   progress: float | None = None):
        self.update_lbl.set_label(text)
        if button_label:
            self.update_btn.set_visible(True)
            self.update_btn.set_label(button_label)
            self.update_btn.set_sensitive(bool(sensitive))
        else:
            self.update_btn.set_visible(False)
        if progress is None:
            self.update_progress.set_visible(False)
        else:
            self.update_progress.set_visible(True)
            self.update_progress.set_fraction(max(0.0, min(1.0, float(progress))))

    def on_status(self, status):
        st = status or {}
        self.core_lbl.set_label(f"Service version {st.get('version') or 'unknown'} · mode {st.get('system_proxy') or 'clear'}")
        if self.app.controller.data_dir:
            self.data_lbl.set_label(f"Data folder: {self.app.controller.data_dir}")


# --------------------------------------------------------------------------
# Application
# --------------------------------------------------------------------------
class Dela3VpnApp(Adw.Application):
    def __init__(self, data_dir=None, host="127.0.0.1", port=10820, allow_launch=True):
        super().__init__(application_id="io.github.dela3.Dela3Vpn",
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.controller = CoreController(data_dir=data_dir, host=host, port=port, allow_launch=allow_launch)
        self.window = None
        self.status = None
        self.settings = None
        self.settings_response = None
        self.locations = []
        self.accounts = []
        self.core_ready = False
        self.core_error = ""
        self.current_page = "home"
        self._status_busy = False
        self._status_fail = 0
        self._reconnecting = False
        self._tick_source = None
        self._pages = {}
        self._nav_rows = {}
        self.prefs = Prefs()
        self.sounds = Sounds(self.prefs)
        self.place = place_mod.place_or_default(self.prefs.get("place"))
        self._place_busy = False
        self.tray: TrayIcon | None = None
        self._hidden_to_tray = False
        self._tray_notice_shown = False
        self._quitting = False
        self._tray_key = None
        self._pending_actions: list[str] = []
        self._suppress_present = False
        # -- auto-update state --
        self.update_info: dict | None = None      # newer release found on GitHub
        self.update_status: dict | None = None    # core's "update" status, when it supports updates
        self.update_error = ""
        self.update_wanted = ""
        self._update_checking = False
        self._update_busy = False
        self._update_installing = False
        self._update_last_check = 0.0
        self._update_auto_tried = ""
        self._update_fail_key: tuple | None = None
        self._update_last_key: tuple | None = None
        self._cli_data_dir = data_dir

    # -- app lifecycle ----------------------------------------------------
    def do_startup(self):
        Adw.Application.do_startup(self)
        style = Adw.StyleManager.get_default()
        style.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        css_path = resource_dir() / "style.css"
        if css_path.is_file():
            provider = Gtk.CssProvider()
            provider.load_from_path(str(css_path))
            display = Gdk.Display.get_default()
            if display:
                Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self._add_action("backup-export", self._backup_export)
        self._add_action("backup-import", self._backup_import)
        self._add_action("quit", self.quit_app)
        self._add_action("quick-connect", lambda: self._dispatch_action("connect"))
        self._add_action("disconnect", lambda: self._dispatch_action("disconnect"))
        self._add_action("toggle-connection", lambda: self._dispatch_action("toggle"))
        self._add_action("open-settings", lambda: self._dispatch_action("settings"))
        self._add_action("show-accounts", lambda: (self.show_window(), self.switch_page("accounts")))
        for action, accels in (
            ("app.quick-connect", ["<Control><Shift>c"]),
            ("app.toggle-connection", ["<Control><Shift>d"]),
            ("app.open-settings", ["<Control>comma"]),
            ("app.quit", ["<Control>q"]),
        ):
            self.set_accels_for_action(action, accels)
        GLib.set_application_name("Dela3 VPN")
        Gtk.Window.set_default_icon_name("io.github.dela3.Dela3Vpn")
        self.sounds.prepare()

    # -- tray / window visibility -------------------------------------------
    def _start_tray(self):
        try:
            tray = create_tray("io.github.dela3.Dela3Vpn", "io.github.dela3.Dela3Vpn", {
                "show": self.show_window,
                "toggle": self.tray_toggle,
                "connect": self.tray_connect,
                "disconnect": self.tray_disconnect,
                "settings": self.tray_settings,
                "quit": self.quit_app,
            }, title=APP_NAME)
            self.tray = tray if tray.start() else None
        except Exception:
            traceback.print_exc()
            self.tray = None
        self._tray_key = None
        self._update_tray()

    def show_window(self):
        if self.window is None:
            return
        self._hidden_to_tray = False
        self.window.set_visible(True)
        self.window.present()
        home = getattr(self, "_pages", {}).get("home")
        if home is not None and self.current_page == "home":
            home.set_active(True)

    def hide_window(self):
        if self.window is not None:
            self.window.set_visible(False)
        home = getattr(self, "_pages", {}).get("home")
        if home is not None:
            home.set_active(False)
        self._hidden_to_tray = True
        if not self._tray_notice_shown:
            self._tray_notice_shown = True
            try:
                note = Gio.Notification.new("Dela3 VPN is still running")
                note.set_body("It stays connected in the system tray. Click the tray icon to open it again.")
                note.set_icon(Gio.ThemedIcon.new("io.github.dela3.Dela3Vpn"))
                self.send_notification("tray", note)
            except Exception:
                pass

    def _on_close_request(self, *_args):
        if self._quitting:
            return False
        self.hide_window()
        return True

    def quit_app(self):
        self._quitting = True
        try:
            if self.tray is not None:
                self.tray.stop()
        except Exception:
            pass
        try:
            self.controller.shutdown()
        except Exception:
            pass
        self.quit()

    def do_shutdown(self):
        try:
            self.controller.shutdown()
        except Exception:
            pass
        Adw.Application.do_shutdown(self)

    def tray_toggle(self):
        if not self.core_ready:
            return
        if self.state_key() in ("connected", "connecting"):
            self.power(False)
        else:
            self.power(True)

    def tray_connect(self):
        if not self.core_ready:
            return
        if self.state_key() not in ("connected", "connecting"):
            self.power(True)

    def tray_disconnect(self):
        if not self.core_ready:
            return
        if self.state_key() in ("connected", "connecting"):
            self.power(False)

    def tray_settings(self):
        self.show_window()
        self.switch_page("settings")

    def _update_tray(self):
        if self.tray is None:
            return
        state = self.state_key() if self.core_ready else "unknown"
        st = self.status or {}
        exit_info = st.get("exit") or {}
        live = state in ("connected", "connecting")
        if state == "connected":
            icon_state = "connected"
            place = ", ".join(x for x in (exit_info.get("city"), exit_info.get("country_name")) if x)
            line = "Connected" + (f" · {place}" if place else "")
        elif state == "connecting":
            icon_state = "idle"
            line = "Connecting…"
        elif state == "unknown":
            icon_state = "off"
            line = "Service offline"
        elif state == "error":
            icon_state = "off"
            line = "Connection failed"
        else:
            icon_state = "off"
            line = "Disconnected"
        can_connect = bool(self.core_ready) and not live
        can_disconnect = bool(self.core_ready) and live
        key = (icon_state, line, can_connect, can_disconnect)
        if key == self._tray_key:
            return
        self._tray_key = key
        try:
            self.tray.update(icon_state=icon_state, status_line=line,
                             can_connect=can_connect, can_disconnect=can_disconnect)
        except Exception:
            traceback.print_exc()

    def _add_action(self, name, handler):
        action = Gio.SimpleAction.new(name, None)
        action.connect("activate", lambda *_: handler())
        self.add_action(action)

    def do_activate(self):
        if self.window is None:
            self._build_ui()
            if self._suppress_present:
                self._hidden_to_tray = True
            else:
                self.window.present()
            self._suppress_present = False
            self._start_tray()
            threading.Thread(target=self.sounds.prepare, daemon=True).start()
            self._bootstrap()
            GLib.timeout_add(600, self._startup_place)
            GLib.timeout_add(700, self._drain_pending)
        elif not self._suppress_present:
            self.show_window()

    # -- command line actions (desktop entry, launcher, second instance) ----
    def do_command_line(self, cmdline):
        args = list(cmdline.get_arguments()[1:])
        action = "show"
        for a in args:
            if a in ("--quick-connect", "--connect"):
                action = "connect"
            elif a == "--disconnect":
                action = "disconnect"
            elif a == "--toggle":
                action = "toggle"
            elif a == "--settings":
                action = "settings"
            elif a == "--quit":
                action = "quit"
            elif a == "--show":
                action = "show"
        if "--status" in args:
            text = self.status_line() if self.window is not None else "Dela3 VPN is not running"
            cmdline.print_literal(text + "\n")
            return 0
        fresh = self.window is None
        if action == "connect":
            self._dispatch_action("connect", activate=fresh)
        elif action == "disconnect":
            self._dispatch_action("disconnect", activate=fresh)
        elif action == "toggle":
            self._dispatch_action("toggle", activate=fresh)
        elif action == "quit":
            if fresh:
                return 0
            self.quit_app()
        elif action == "settings":
            self._dispatch_action("settings", activate=True)
        elif any(a in ("--hidden", "--autostart") for a in args):
            # Started by the computer or the updater: stay in the tray until
            # the user opens the window.
            if fresh:
                self._suppress_present = True
                self.activate()
        else:
            self.activate()
        return 0

    def status_line(self) -> str:
        state = self.state_key() if self.core_ready else "offline"
        st = self.status or {}
        exit_info = st.get("exit") or {}
        place = ", ".join(x for x in (exit_info.get("city"), exit_info.get("country_name")) if x)
        if state == "connected":
            return "Connected" + (f" to {place}" if place else "")
        if state == "connecting":
            return "Connecting"
        if not self.core_ready:
            return "Service offline"
        return "Disconnected"

    def _dispatch_action(self, action: str, activate: bool = False):
        if action in ("connect", "disconnect", "toggle") and activate and self.window is None:
            self._suppress_present = True
            self.activate()
        elif self.window is None:
            self._suppress_present = False
            self.activate()
        if action == "settings":
            self.show_window()
            self.switch_page("settings")
            return
        if action == "show":
            self.show_window()
            return
        if action in ("connect", "disconnect", "toggle"):
            if self.core_ready:
                self._run_connection_action(action)
            else:
                self._pending_actions.append(action)

    def _run_connection_action(self, action: str):
        if action == "connect":
            if self.state_key() not in ("connected", "connecting"):
                self.power(True)
        elif action == "disconnect":
            if self.state_key() in ("connected", "connecting"):
                self.power(False)
        elif action == "toggle":
            self.tray_toggle()

    def _drain_pending(self):
        if not self._pending_actions:
            return False
        if not self.core_ready:
            return True
        pending, self._pending_actions = self._pending_actions, []
        for action in pending:
            try:
                self._run_connection_action(action)
            except Exception:
                traceback.print_exc()
        return False

    def _build_ui(self):
        self.window = Adw.ApplicationWindow(application=self)
        self.window.add_css_class("app-window")
        self.window.set_title("Dela3 VPN")
        self.window.set_default_size(1100, 740)
        self.window.set_size_request(900, 620)
        self.window.connect("close-request", self._on_close_request)

        root = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, hexpand=True, vexpand=True)
        root.append(self._build_sidebar())
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=150,
                               hexpand=True, vexpand=True)
        root.append(self.stack)

        self.toast_overlay = Adw.ToastOverlay()
        self.toast_overlay.set_child(root)
        self.window.set_content(self.toast_overlay)

        self._pages = {
            "home": HomePage(self),
            "locations": LocationsPage(self),
            "accounts": AccountsPage(self),
            "settings": SettingsPage(self),
            "logs": LogsPage(self),
            "about": AboutPage(self),
        }
        # status widgets live in the Home panel; the app updates them from here
        home = self._pages["home"]
        self.side_title = home.side_title
        self.side_sub = home.side_sub
        self.side_account = home.side_account
        for key, _title, _icon in NAV_ITEMS:
            self.stack.add_named(self._pages[key].widget, key)
        self.switch_page("home")

    def _build_sidebar(self):
        rail = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, width_request=68, css_classes=["rail"])

        brand = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, halign=Gtk.Align.CENTER)
        brand.set_margin_top(12)
        brand.set_margin_bottom(10)
        icon = Gtk.Image.new_from_icon_name("io.github.dela3.Dela3Vpn")
        icon.set_pixel_size(30)
        icon.add_css_class("brand-icon")
        brand.append(icon)
        rail.append(brand)

        self.nav_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, css_classes=["nav-list"])
        self.nav_list.set_activate_on_single_click(True)
        self.nav_list.connect("row-activated", self._on_nav_activated)
        for key, title, icon_name in NAV_ITEMS:
            row = Gtk.ListBoxRow()
            row.add_css_class("rail-row")
            row.page_key = key
            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, halign=Gtk.Align.CENTER,
                              css_classes=["rail-row-content"])
            img = Gtk.Image.new_from_icon_name(icon_name)
            img.set_pixel_size(19)
            img.add_css_class("nav-row-image")
            lbl = Gtk.Label(label=title, css_classes=["rail-label"])
            content.append(img)
            content.append(lbl)
            row.set_child(content)
            row.set_tooltip_text(title)
            self.nav_list.append(row)
            self._nav_rows[key] = row
        rail.append(self.nav_list)

        spacer = Gtk.Box(vexpand=True)
        rail.append(spacer)

        menu = Gio.Menu()
        conn = Gio.Menu()
        conn.append("Quick Connect", "app.quick-connect")
        conn.append("Disconnect", "app.disconnect")
        conn.append("Toggle connection", "app.toggle-connection")
        menu.append_section(None, conn)
        extra = Gio.Menu()
        extra.append("Settings", "app.open-settings")
        extra.append("Accounts and backup", "app.show-accounts")
        menu.append_section(None, extra)
        tail = Gio.Menu()
        tail.append("Quit Dela3 VPN", "app.quit")
        menu.append_section(None, tail)
        menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                  tooltip_text="Menu", halign=Gtk.Align.CENTER,
                                  css_classes=["rail-menu-btn"])
        menu_btn.set_margin_bottom(10)
        rail.append(menu_btn)
        return rail

    def _on_nav_activated(self, _listbox, row):
        self.switch_page(getattr(row, "page_key", "home"))

    def switch_page(self, key):
        if key not in self._pages:
            return
        self.current_page = key
        self.stack.set_visible_child_name(key)
        row = self._nav_rows.get(key)
        if row is not None and self.nav_list.get_selected_row() is not row:
            self.nav_list.select_row(row)
        home = self._pages.get("home")
        if home is not None and hasattr(home, "set_active"):
            home.set_active(key == "home")
        page = self._pages[key]
        if hasattr(page, "on_show"):
            page.on_show()
        if key == "home":
            page.on_status(self.status)
        elif key == "settings":
            page.on_status(self.status)
        elif key == "about":
            page.on_status(self.status)

    # -- core bootstrap / data loading ------------------------------------
    def _bootstrap(self):
        self._set_core_state(False, "Starting the VPN service…")
        self.call(self.controller.connect, self._on_core_connected, self._on_core_failed)

    def reconnect_core(self):
        if self._reconnecting:
            return
        self._reconnecting = True
        self.toast("Trying to reach the VPN service…")

        def done(status):
            self._reconnecting = False
            self._on_core_connected(status)

        def fail(exc):
            self._reconnecting = False
            self._on_core_failed(exc)

        self.call(self.controller.connect, done, fail)

    def _set_core_state(self, ready: bool, error: str = ""):
        self.core_ready = ready
        self.core_error = error
        if not ready:
            self._update_sidebar(None)
            self._pages["home"].on_status(None)
            self._update_tray()

    def _on_core_connected(self, status):
        self.controller.refresh_token()
        self._set_core_state(True, "")
        if status:
            self.status = status
        self.refresh_status()
        self.refresh_settings()
        self.refresh_locations()
        self.refresh_accounts()
        if self._tick_source is None:
            self._tick_source = GLib.timeout_add(1000, self._tick)
        GLib.idle_add(self._drain_pending)

    def _on_core_failed(self, exc):
        msg = getattr(exc, "message", str(exc))
        self._set_core_state(False, msg)
        # sidebar shows the failure too
        self.side_title.set_label("Service offline")
        self.side_sub.set_label(msg)

    @property
    def api(self) -> ApiClient:
        return self.controller.api

    # -- periodic status --------------------------------------------------
    def _tick(self):
        if self.core_ready and not self._status_busy:
            self._status_busy = True
            self.call(self.api.get_status, self._on_status, self._on_status_error)
        if (self.core_ready and not self._update_checking
                and time.monotonic() - self._update_last_check > CHECK_EVERY):
            self.check_updates(manual=False)
        return True

    def _on_status(self, status):
        self._status_busy = False
        self._status_fail = 0
        if not isinstance(status, dict):
            return
        self.status = status
        if not self.core_ready:
            self._set_core_state(True, "")
        self._on_update_status(status.get("update"))
        self._update_sidebar(status)
        for page in self._pages.values():
            if hasattr(page, "on_status"):
                page.on_status(status)
        self._update_tray()
        # refresh accounts in the background now and then (quota / status)
        self._status_ticks = getattr(self, "_status_ticks", 0) + 1
        if self._status_ticks % 10 == 0:
            self.refresh_accounts()

    # -- auto-update ------------------------------------------------------
    def _core_update_supported(self) -> bool:
        return isinstance(self.update_status, dict)

    def _update_proxy(self):
        st = self.status or {}
        if self.state_key() != "connected":
            return None
        proxy = st.get("proxy") or {}
        if proxy.get("login_required"):
            return None
        return proxy.get("listen") or None

    def check_updates(self, manual: bool = False):
        if self._update_checking:
            if manual:
                self.toast("Already checking for updates")
            return
        if manual:
            self._update_last_check = 0.0
        self._update_checking = True
        self._about_sync()
        proxy = self._update_proxy()

        def done(info):
            self._update_checking = False
            self._update_last_check = time.monotonic()
            self.update_error = ""
            self.update_info = info if isinstance(info, dict) else None
            if manual and self.update_info:
                self.toast(f"Dela3 VPN {self.update_info['version']} is available")
            elif manual:
                self.toast(f"Dela3 VPN {APP_VERSION} is up to date")
            if self.update_info:
                self._maybe_auto_download()
            self._about_sync()
            self._pages["home"].refresh_banner()

        def fail(exc):
            self._update_checking = False
            self._update_last_check = time.monotonic()
            self.update_error = getattr(exc, "message", str(exc))
            if manual:
                self.toast(self.update_error)
            self._about_sync()
            self._pages["home"].refresh_banner()

        self.call(lambda: updater.fetch_latest(APP_VERSION, proxy=proxy), done, fail)

    def _maybe_auto_download(self):
        ver = (self.update_info or {}).get("version")
        if not ver or not self._core_update_supported() or self._update_installing:
            return
        st = self.update_status or {}
        state = st.get("state") or "idle"
        if state in ("downloading", "ready", "installing"):
            return
        if state == "failed" and st.get("version") == ver:
            return
        if self._update_auto_tried == ver:
            return
        self._update_auto_tried = ver
        self.start_update_download(ver, automatic=True)

    def start_update_download(self, version: str, automatic: bool = False):
        if not version or self._update_busy or self._update_installing:
            return
        if not self._core_update_supported():
            info = self.update_info or {"version": version}
            self.open_uri(updater.release_download_url(info))
            return
        self._update_busy = True
        self.update_wanted = version
        self.update_error = ""
        self._about_sync()

        def done(_res):
            self._update_busy = False
            self.refresh_status()

        def fail(exc):
            self._update_busy = False
            self.update_wanted = ""
            self.update_error = getattr(exc, "message", str(exc))
            if not automatic:
                self.toast(f"Update failed: {self.update_error}")
            self._about_sync()
            self._pages["home"].refresh_banner()

        self.call(lambda: self.api.post("/api/update/download", {"version": version}), done, fail)

    def restart_args(self) -> list[str]:
        """Arguments the core passes to the app it starts after an update."""
        out: list[str] = []
        if self._hidden_to_tray:
            out.append("--hidden")
        if self._cli_data_dir and self.controller.data_dir is not None:
            out.append(f"--data-dir={self.controller.data_dir}")
        return out

    def install_update(self, version: str):
        if not version or self._update_busy or self._update_installing:
            return
        if not self._core_update_supported():
            self.open_uri(updater.release_download_url(self.update_info or {"version": version}))
            return
        self._update_busy = True
        self._about_sync()
        payload = {"version": version, "pid": os.getpid(), "args": self.restart_args()}

        def done(_res):
            self._update_busy = False
            self._update_installing = True
            self._about_sync()
            self.toast(f"Installing Dela3 VPN {version}. The app will restart.")
            GLib.timeout_add(500, self._quit_for_update)

        def fail(exc):
            self._update_busy = False
            self.update_error = getattr(exc, "message", str(exc))
            self.toast(f"Could not install the update: {self.update_error}")
            self._about_sync()

        self.call(lambda: self.api.post("/api/update/install", payload), done, fail)

    def _quit_for_update(self):
        self.quit_app()
        return False

    def on_update_button(self):
        if self._update_checking or self._update_installing or self._update_busy:
            return
        st = self.update_status or {}
        state = st.get("state") or "idle"
        ver = (self.update_info or {}).get("version")
        if not ver and state in ("downloading", "ready", "installing") and updater.is_newer(st.get("version"), APP_VERSION):
            ver = st.get("version")
        if not ver:
            self.check_updates(manual=True)
            return
        if state == "ready" and st.get("version") == ver and self._core_update_supported():
            self.install_update(ver)
        elif state == "downloading" and st.get("version") == ver:
            self.toast("The update is still downloading")
        elif not self._core_update_supported():
            self.open_uri(updater.release_download_url(self.update_info or {"version": ver}))
        else:
            self.start_update_download(ver)

    def _on_update_status(self, u):
        if not isinstance(u, dict):
            self.update_status = None
            self._about_sync()
            return
        self.update_status = u
        state = u.get("state") or "idle"
        st_ver = u.get("version") or ""
        last = u.get("last")
        if isinstance(last, dict):
            key = (last.get("from"), last.get("to"), bool(last.get("ok")), last.get("error") or "")
            if key != self._update_last_key:
                self._update_last_key = key
                if last.get("ok"):
                    self.toast(f"Dela3 VPN updated to {last.get('to')}")
                else:
                    self.toast(f"Update to {last.get('to')} failed: {last.get('error') or 'unknown error'}")
        if state == "failed":
            err = u.get("error") or "unknown error"
            key = ("failed", st_ver, err)
            if key != self._update_fail_key:
                self._update_fail_key = key
                if self.update_wanted == st_ver:
                    self.toast(f"Update download failed: {err}")
            self.update_error = err
        elif state in ("downloading", "ready", "installing"):
            self.update_error = ""
        if self.update_info and not self._update_installing:
            ver = self.update_info.get("version")
            if state in ("idle", "failed") and st_ver != ver and not (state == "failed" and st_ver == ver):
                self._maybe_auto_download()
        self._about_sync()

    def _about_sync(self):
        about = self._pages.get("about")
        if about is None or not hasattr(about, "set_update"):
            return
        st = self.update_status or {}
        state = st.get("state") or "idle"
        st_ver = st.get("version") or ""
        core_ok = self._core_update_supported()
        if (not self.update_info and state in ("downloading", "ready", "installing")
                and updater.is_newer(st_ver, APP_VERSION)):
            ver = st_ver
        else:
            ver = (self.update_info or {}).get("version") or st_ver
        text = ""
        label = None
        progress = None
        sensitive = True
        if self._update_installing or state == "installing":
            text = f"Installing Dela3 VPN {ver}… the app will restart."
        elif self._update_checking:
            text = "Checking GitHub for updates…"
            label = "Check for updates"
            sensitive = False
        elif self.update_info or (core_ok and ver and updater.is_newer(ver, APP_VERSION)):
            if not core_ok:
                text = f"Dela3 VPN {ver} is available on GitHub."
                label = "Download"
            elif self._update_busy:
                text = f"Starting the update to {ver}…"
            elif state == "downloading" and st_ver == ver:
                done, total = st.get("done") or 0, st.get("total") or 0
                if total > 0:
                    progress = done / total
                    text = f"Downloading Dela3 VPN {ver}… {int(progress * 100)}% ({fmt_bytes(done)} of {fmt_bytes(total)})"
                else:
                    progress = 0.0
                    text = f"Downloading Dela3 VPN {ver}… {fmt_bytes(done)}"
            elif state == "ready" and st_ver == ver:
                text = f"Dela3 VPN {ver} is downloaded and ready to install."
                label = "Restart & install"
            elif state == "failed" and st_ver == ver:
                text = f"Update to {ver} failed: {st.get('error') or 'unknown error'}"
                label = "Retry"
            else:
                text = f"Dela3 VPN {ver} is available."
                label = "Install update"
        elif self.update_error:
            text = self.update_error
            label = "Check for updates"
        elif self._update_last_check:
            text = f"Dela3 VPN {APP_VERSION} is up to date."
            label = "Check for updates"
        else:
            text = "Updates are downloaded from GitHub releases."
            label = "Check for updates"
        if not self._update_installing and state != "installing":
            last = st.get("last")
            if isinstance(last, dict) and not last.get("ok") and not self.update_info and not self.update_error:
                text += f" The last update failed: {last.get('error') or 'unknown error'}"
        about.set_update(text, label, sensitive, progress)

    def update_banner(self):
        """The update notice for the home banner, or None."""
        if self._update_installing:
            return None
        st = self.update_status or {}
        state = st.get("state") or "idle"
        st_ver = st.get("version") or ""
        ver = (self.update_info or {}).get("version")
        if not ver and state in ("downloading", "ready", "installing") and updater.is_newer(st_ver, APP_VERSION):
            ver = st_ver
        if not ver:
            return None
        if not self._core_update_supported():
            return (f"Dela3 VPN {ver} is available", "Download",
                    lambda: self.open_uri(updater.release_download_url(self.update_info or {"version": ver})))
        if state == "ready" and st_ver == ver:
            return (f"Dela3 VPN {ver} is ready to install", "Restart & install",
                    lambda: self.install_update(ver))
        if state == "downloading" and st_ver == ver:
            done, total = st.get("done") or 0, st.get("total") or 0
            pct = f" {int(done / total * 100)}%" if total > 0 else ""
            return (f"Downloading Dela3 VPN {ver}…{pct}", "", None)
        if state == "failed" and st_ver == ver:
            return (f"Update to {ver} failed", "Retry", lambda: self.start_update_download(ver))
        if state == "installing":
            return None
        return (f"Dela3 VPN {ver} is available", "Install", lambda: self.start_update_download(ver))

    def _on_status_error(self, exc):
        self._status_busy = False
        self._status_fail += 1
        if self._status_fail >= 2:
            self._set_core_state(False, getattr(exc, "message", str(exc)))
            self.side_title.set_label("Service offline")
            self.side_sub.set_label(getattr(exc, "message", str(exc)))
            self._pages["home"].on_status(self.status)
            self._pages["settings"].on_status(self.status)
            self._update_tray()

    def refresh_status(self):
        if not self.core_ready:
            return

        def done(status):
            self._status_busy = False
            self._on_status(status)

        def fail(exc):
            self._on_status_error(exc)

        self._status_busy = True
        self.call(self.api.get_status, done, fail)

    def refresh_settings(self):
        if not self.core_ready:
            return

        def done(response):
            if not isinstance(response, dict):
                return
            self.settings_response = response
            self.settings = response.get("config") or {}
            self._pages["settings"].load(response)
            self._pages["home"].on_settings(self.settings)
            self._pages["locations"].set_chosen(((self.settings.get("proxy") or {}).get("country") or ""))
            if self.status:
                self._update_sidebar(self.status)
            self._update_tray()

        self.call(lambda: self.api.get("/api/settings"), done, None)

    def refresh_locations(self):
        if not self.core_ready:
            return

        def done(response):
            self.locations = (response or {}).get("locations") or []
            chosen = ((self.settings or {}).get("proxy") or {}).get("country") or ""
            self._pages["locations"].load(self.locations, chosen)
            self._pages["home"].on_locations(self.locations)

        self.call(lambda: self.api.get("/api/locations"), done, None)

    def refresh_accounts(self):
        if not self.core_ready:
            return

        def done(response):
            self.accounts = (response or {}).get("accounts") or []
            self._pages["accounts"].load(self.accounts)

        self.call(lambda: self.api.get("/api/accounts"), done, None)

    def on_accounts_changed(self):
        self.refresh_accounts()
        self.refresh_status()

    def on_account_added(self, view):
        email = ""
        if isinstance(view, dict):
            email = view.get("email") or ""
        self.toast(f"Account added{f': {email}' if email else ''}")
        self.on_accounts_changed()
        self.refresh_settings()

    # -- status helpers ---------------------------------------------------
    def state_key(self):
        st = self.status
        if not st:
            return "unknown"
        if st.get("connect_pending"):
            return "connecting"
        phase = (st.get("state") or {}).get("phase")
        if phase == "running":
            return "connected"
        if phase == "starting":
            return "connecting"
        if phase == "off":
            return "off"
        if phase == "error":
            return "error"
        if phase == "waiting":
            return "waiting"
        return "unknown"

    def _update_sidebar(self, status):
        state = self.state_key()
        st = status or {}
        st_state = st.get("state") or {}
        if state == "connected":
            self.side_title.set_label("Protected")
            exit_info = st.get("exit") or {}
            place = ", ".join(x for x in (exit_info.get("city"), exit_info.get("country_name")) if x)
            self.side_sub.set_label(place or "Connection is encrypted")
        elif state == "connecting":
            self.side_title.set_label("Connecting…")
            self.side_sub.set_label(st_state.get("message") or "Opening the secure tunnel")
        elif state in ("off", "waiting"):
            self.side_title.set_label("Not protected")
            if state == "off":
                self.side_sub.set_label("VPN is off")
            else:
                self.side_sub.set_label(st_state.get("message") or "Not connected")
        elif state == "error":
            self.side_title.set_label("Connection failed")
            self.side_sub.set_label(str(st.get("connect_failure") or st_state.get("message") or "Try again"))
        else:
            self.side_title.set_label("Starting…")
            self.side_sub.set_label("")
        active = st.get("active_account") or {}
        if active:
            self.side_account.set_label(active.get("email") or active.get("name") or "")
        else:
            self.side_account.set_label("No account")

    # -- place (approximate city on the map) --------------------------------
    def _startup_place(self):
        saved = self.prefs.get("place")
        if saved:
            self.apply_place(saved, save=False)
        consent = self.prefs.get("geo_consent")
        if consent is None:
            self.ask_place_permission()
        elif consent is True and not saved:
            self._fetch_place()
        return False

    def ask_place_permission(self):
        dialog = Adw.AlertDialog(
            heading="Show your place on the map?",
            body="Dela3 VPN can find your approximate location from your internet address and show "
                 "the flag of your place on the map. The address itself is never shown or stored.")
        dialog.add_response("deny", "Not now")
        dialog.add_response("allow", "Allow")
        dialog.set_response_appearance("allow", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_close_response("deny")
        dialog.connect("response", self._on_place_permission)
        dialog.present(self.window)

    def _on_place_permission(self, _dialog, response):
        if response == "allow":
            self.prefs.set("geo_consent", True)
            self._fetch_place()
        else:
            if self.prefs.get("geo_consent") is None:
                self.prefs.set("geo_consent", False)
            if self.window is not None:
                self.toast("You can set your place any time in Settings")

    def request_place(self):
        if self.prefs.get("geo_consent") is True:
            self._fetch_place()
        else:
            self.ask_place_permission()

    def _fetch_place(self):
        if self._place_busy:
            return
        self._place_busy = True

        def done(place):
            self._place_busy = False
            if not place:
                self.toast("Could not find your place from the internet address")
                return
            self.apply_place(place, save=True)

        def fail(_exc):
            self._place_busy = False
            self.toast("Could not look up your place")

        self.call(place_mod.fetch_place, done, fail)

    def apply_place(self, place, save=False):
        resolved = place_mod.place_or_default(place)
        self.place = resolved
        if save:
            self.prefs.set("place", {k: resolved.get(k) for k in
                                     ("lat", "lon", "city", "country", "country_code", "label")})
        home = self._pages.get("home")
        if home is not None:
            home.set_place(resolved)
        settings = self._pages.get("settings")
        if settings is not None:
            settings.on_place(resolved)
        if self.status is not None:
            self._update_sidebar(self.status)

    # -- connection mode / whole-computer service ---------------------------
    def set_connection_mode(self, mode, on_done=None, on_error=None):
        if not self.core_ready:
            if on_error:
                on_error(ApiError("The VPN service is not reachable"))
            return

        def done(_res):
            self.refresh_status()
            self.refresh_settings()
            if on_done:
                on_done(mode)

        def fail(exc):
            self.toast(f"Could not change mode: {getattr(exc, 'message', exc)}")
            if on_error:
                on_error(exc)

        self.call(lambda: self.api.post("/api/system-proxy", {"mode": mode}), done, fail)

    def install_tun_service(self, on_done=None, on_error=None):
        binary = self.controller.find_tun_binary()
        if not binary:
            msg = "The whole-computer helper program was not found beside the VPN service."
            self._show_tun_install_error(msg, binary)
            if on_error:
                on_error(ApiError(msg))
            return
        self.toast("Asking for permission to install the whole-computer service…")

        def work():
            return subprocess.run([binary, "install"], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, timeout=900)

        def done(proc):
            rc = proc.returncode
            if rc == 0:
                self.toast("Whole-computer service installed")
                self.refresh_status()
                self.refresh_settings()
                if on_done:
                    on_done()
                return
            if rc == 3:
                self.toast("Installation cancelled")
                if on_error:
                    on_error(ApiError("Installation cancelled"))
                return
            err = (proc.stderr or proc.stdout or "").strip()
            detail = err.splitlines()[0] if err else f"The helper stopped with code {rc}"
            self._show_tun_install_error(detail, binary)
            if on_error:
                on_error(ApiError(detail))

        def fail(exc):
            detail = str(exc)
            self._show_tun_install_error(detail, binary)
            if on_error:
                on_error(exc)

        self.call(work, done, fail)

    def _show_tun_install_error(self, detail, binary=None):
        if self.window is None:
            return
        cmd = f"sudo {binary or 'dela3-tun'} install"
        dialog = Adw.AlertDialog(
            heading="Could not install the whole-computer service",
            body=f"{detail}\n\nYou can also run this command in a terminal:\n\n{cmd}")
        dialog.add_response("ok", "OK")
        dialog.set_close_response("ok")
        dialog.present(self.window)

    # -- actions ----------------------------------------------------------
    def call(self, fn, on_done=None, on_error=None):
        def worker():
            try:
                result = fn()
            except ApiError as exc:
                if on_error:
                    ui_call(on_error, exc)
                else:
                    ui_call(self.toast, exc.message)
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                if on_error:
                    ui_call(on_error, exc)
                else:
                    ui_call(self.toast, f"Error: {exc}")
            else:
                if on_done:
                    ui_call(on_done, result)

        threading.Thread(target=worker, daemon=True).start()

    def power(self, on: bool):
        if not self.core_ready:
            return
        self.sounds.play("connect" if on else "disconnect")
        self.toast("Connecting…" if on else "Disconnecting…")

        def done(_res):
            self.refresh_status()
            GLib.timeout_add(700, self._refresh_status_once)
            GLib.timeout_add(1800, self._refresh_status_once)

        def fail(exc):
            self.toast(f"Could not {('connect' if on else 'disconnect')}: {getattr(exc, 'message', exc)}")
            self.refresh_status()

        self.call(lambda: self.api.post("/api/power", {"on": on}), done, fail)
        # optimistic UI
        if on and self.status is not None:
            st = dict(self.status)
            st["connect_pending"] = True
            self._on_status(st)
        elif not on:
            st = copy.deepcopy(self.status or {})
            st.pop("connect_pending", None)
            st.pop("connect_failure", None)
            st["state"] = {"phase": "off", "message": "Proxy off"}
            self._on_status(st)

    def _refresh_status_once(self):
        self.refresh_status()
        return False

    def toast(self, text: str):
        try:
            self.toast_overlay.add_toast(Adw.Toast.new(str(text)))
        except Exception:
            print(text)

    def copy_text(self, text: str):
        display = Gdk.Display.get_default()
        if display:
            display.get_clipboard().set(text)

    def open_uri(self, uri: str):
        try:
            launcher = Gtk.UriLauncher.new(uri)
            launcher.launch(self.window, None, None)
        except Exception:
            self.toast("Could not open browser")

    def open_folder(self):
        data_dir = self.controller.data_dir
        if not data_dir:
            return
        try:
            launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(str(data_dir)))
            launcher.launch(self.window, None, None)
        except Exception:
            self.toast(f"Data folder: {data_dir}")

    def confirm(self, heading: str, body: str, action: str, label: str, callback, destructive=False):
        def on_response(dialog, response):
            if response == action:
                callback()

        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response(action, label)
        if destructive:
            dialog.set_response_appearance(action, Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_close_response("cancel")
        dialog.connect("response", on_response)
        dialog.present(self.window)

    # -- backups ----------------------------------------------------------
    def _backup_export(self):
        if not self.core_ready:
            return
        self.toast("Preparing backup…")

        def done(data):
            if not isinstance(data, (bytes, bytearray)):
                self.toast("Backup export failed")
                return
            name = "Dela3-VPN-backup-" + time.strftime("%Y-%m-%d_%H-%M-%S") + ".zip"
            dialog = Gtk.FileDialog(title="Save backup", initial_name=name)
            dialog.save(self.window, None, lambda d, res: self._save_backup(d, res, bytes(data)))

        self.call(lambda: self.api.get("/api/backup", timeout=60), done,
                  lambda exc: self.toast(f"Backup export failed: {getattr(exc, 'message', exc)}"))

    def _save_backup(self, dialog, result, data: bytes):
        try:
            gfile = dialog.save_finish(result)
        except GLib.Error:
            return
        path = gfile.get_path()
        if not path:
            self.toast("Could not save there")
            return
        try:
            Path(path).write_bytes(data)
            self.toast(f"Backup saved: {Path(path).name}")
        except OSError as exc:
            self.toast(f"Could not save backup: {exc}")

    def _backup_import(self):
        if not self.core_ready:
            return
        dialog = Gtk.FileDialog(title="Choose backup file (.zip)")
        dialog.open(self.window, None, self._on_import_file)

    def _on_import_file(self, dialog, result):
        try:
            gfile = dialog.open_finish(result)
        except GLib.Error:
            return
        path = gfile.get_path()
        if not path:
            return
        try:
            raw = Path(path).read_bytes()
        except OSError as exc:
            self.toast(f"Could not read file: {exc}")
            return
        b64 = base64.b64encode(raw).decode("ascii")

        def inspected(info):
            accounts = (info or {}).get("accounts") or []
            if not accounts:
                self.toast("No account found in that backup")
                return
            lines = []
            for acc in accounts[:8]:
                state = "update existing" if acc.get("exists") else "new"
                lines.append(f"· {acc.get('email', '?')} ({state})")
            if len(accounts) > 8:
                lines.append(f"… and {len(accounts) - 8} more")
            self.confirm("Import backup?",
                         f"Accounts in this file:\n" + "\n".join(lines) + "\n\nAccount settings in the file are not applied.",
                         "import", "Import", lambda: self._do_import(b64))

        def fail(exc):
            self.toast(f"Import failed: {getattr(exc, 'message', exc)}")

        self.call(lambda: self.api.post("/api/backup/inspect", {"data": b64}, timeout=60), inspected, fail)

    def _do_import(self, b64):
        def done(result):
            result = result or {}
            self.toast(f"Backup imported: {result.get('added', 0)} added, {result.get('updated', 0)} updated")
            self.on_accounts_changed()
            self.refresh_settings()

        self.call(lambda: self.api.post("/api/backup/import", {"data": b64}, timeout=120), done,
                  lambda exc: self.toast(f"Import failed: {getattr(exc, 'message', exc)}"))


# --------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description="Dela3 VPN GTK client")
    parser.add_argument("--data-dir", default=None, help="Core data folder (default: auto-detect)")
    parser.add_argument("--host", default="127.0.0.1", help="Core API host (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=10820, help="Core control API port (default 10820)")
    parser.add_argument("--no-launch", action="store_true", help="Do not start the core; only attach to a running one")
    parser.add_argument("--version", action="store_true", help="Print the app version and exit")
    parser.add_argument("--quick-connect", "--connect", dest="action", action="store_const", const="--quick-connect",
                        help="Connect now (also works when the app is already running)")
    parser.add_argument("--disconnect", dest="action", action="store_const", const="--disconnect",
                        help="Disconnect now")
    parser.add_argument("--toggle", dest="action", action="store_const", const="--toggle",
                        help="Toggle the connection")
    parser.add_argument("--settings", dest="action", action="store_const", const="--settings",
                        help="Show the settings page")
    parser.add_argument("--show", dest="action", action="store_const", const="--show",
                        help="Show the window (default)")
    parser.add_argument("--quit", dest="action", action="store_const", const="--quit",
                        help="Quit the running app")
    parser.add_argument("--status", action="store_true", help="Print the connection state and exit")
    parser.add_argument("--hidden", action="store_true", help="Start in the system tray without showing the window")
    parser.add_argument("--autostart", action="store_true", help="Started with the computer (opens in the tray)")
    args, _unknown = parser.parse_known_args()
    if args.version:
        print(APP_VERSION)
        return 0
    data_dir = args.data_dir
    if data_dir is None:
        for i, a in enumerate(sys.argv[1:]):
            if a.startswith("--data-dir=") and len(a) > 11:
                data_dir = a.split("=", 1)[1]
    app = Dela3VpnApp(data_dir=data_dir, host=args.host, port=args.port, allow_launch=not args.no_launch)
    argv = [sys.argv[0]]
    if args.action:
        argv.append(args.action)
    if args.status:
        argv.append("--status")
    if args.hidden or args.autostart:
        argv.append("--hidden")
    return app.run(argv)


if __name__ == "__main__":
    raise SystemExit(main())

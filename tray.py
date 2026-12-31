"""System tray icon for the Dela3 VPN app.

GTK 4 has no tray API. On Linux this speaks the freedesktop
StatusNotifierItem protocol over the session bus (works with KDE Plasma,
GNOME's AppIndicator extension, Waybar, Quickshell/Noctalia and other
StatusNotifier hosts). On Windows it uses pystray's notification-area icon,
with the same Show / Connect / Disconnect / Settings / Quit menu.
"""
from __future__ import annotations

import math
import os
import struct
import threading
from pathlib import Path

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, Gio, GLib  # noqa: E402

from api import IS_WINDOWS, resource_dir  # noqa: E402

ICON_DIR = resource_dir() / "icons"
ICON_FILES = {
    "connected": "io.github.dela3.Dela3Vpn-connected.png",
    "off": "io.github.dela3.Dela3Vpn-off.png",
    "idle": "io.github.dela3.Dela3Vpn.png",
}

WATCHER_NAME = "org.kde.StatusNotifierWatcher"
WATCHER_PATH = "/StatusNotifierWatcher"

SNI_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="WindowId" type="i" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconPixmap" type="a(iiay)" access="read"/>
    <property name="OverlayIconName" type="s" access="read"/>
    <property name="OverlayIconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionIconName" type="s" access="read"/>
    <property name="AttentionIconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionMovieName" type="s" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <method name="ContextMenu">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="Activate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="SecondaryActivate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="Scroll">
      <arg name="delta" type="i" direction="in"/>
      <arg name="orientation" type="s" direction="in"/>
    </method>
    <signal name="NewTitle"/>
    <signal name="NewIcon"/>
    <signal name="NewAttentionIcon"/>
    <signal name="NewOverlayIcon"/>
    <signal name="NewToolTip"/>
    <signal name="NewStatus">
      <arg name="status" type="s"/>
    </signal>
  </interface>
</node>
"""

MENU_XML = """
<node>
  <interface name="com.canonical.dbusmenu">
    <property name="Version" type="u" access="read"/>
    <property name="TextDirection" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconThemePath" type="as" access="read"/>
    <method name="GetLayout">
      <arg name="parentId" type="i" direction="in"/>
      <arg name="recursionDepth" type="i" direction="in"/>
      <arg name="propertyNames" type="as" direction="in"/>
      <arg name="revision" type="u" direction="out"/>
      <arg name="layout" type="(ia{sv}av)" direction="out"/>
    </method>
    <method name="GetGroupProperties">
      <arg name="ids" type="ai" direction="in"/>
      <arg name="propertyNames" type="as" direction="in"/>
      <arg name="properties" type="a(ia{sv})" direction="out"/>
    </method>
    <method name="GetProperty">
      <arg name="id" type="i" direction="in"/>
      <arg name="name" type="s" direction="in"/>
      <arg name="value" type="v" direction="out"/>
    </method>
    <method name="Event">
      <arg name="id" type="i" direction="in"/>
      <arg name="eventId" type="s" direction="in"/>
      <arg name="data" type="v" direction="in"/>
      <arg name="timestamp" type="u" direction="in"/>
    </method>
    <method name="EventGroup">
      <arg name="events" type="a(isvu)" direction="in"/>
      <arg name="idErrors" type="ai" direction="out"/>
    </method>
    <method name="AboutToShow">
      <arg name="id" type="i" direction="in"/>
      <arg name="needUpdate" type="b" direction="out"/>
    </method>
    <method name="AboutToShowGroup">
      <arg name="ids" type="ai" direction="in"/>
      <arg name="idErrors" type="ai" direction="out"/>
      <arg name="idUpdates" type="ai" direction="out"/>
    </method>
    <signal name="ItemsPropertiesUpdated">
      <arg name="updatedProps" type="a(ia{sv})"/>
      <arg name="removedProps" type="a(ia{sv})"/>
    </signal>
    <signal name="LayoutUpdated">
      <arg name="revision" type="u"/>
      <arg name="parent" type="i"/>
    </signal>
    <signal name="ItemActivationRequested">
      <arg name="id" type="i"/>
      <arg name="timestamp" type="u"/>
    </signal>
  </interface>
</node>
"""


# --------------------------------------------------------------------------
# icon drawing (mirrors icons/io.github.dela3.Dela3Vpn*.svg)
# --------------------------------------------------------------------------
def _rrect(cr, x, y, w, h, r):
    r = min(r, w / 2.0, h / 2.0)
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2.0, 0.0)
    cr.arc(x + w - r, y + h - r, r, 0.0, math.pi / 2.0)
    cr.arc(x + r, y + h - r, r, math.pi / 2.0, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3.0 * math.pi / 2.0)
    cr.close_path()


def draw_icon(cr, size: float, state: str = "off"):
    """Draw the shield app icon into a size x size square. state: off|connected|idle."""
    s = float(size)

    def P(x, y):
        return (x * s / 256.0, y * s / 256.0)

    if state == "connected":
        c0, c1, shield, key = (0.416, 0.361, 1.0), (0.239, 0.545, 1.0), (1.0, 1.0, 1.0), (0.29, 0.39, 0.96)
    elif state == "idle":
        c0, c1, shield, key = (0.416, 0.361, 1.0), (0.239, 0.545, 1.0), (1.0, 1.0, 1.0), (0.29, 0.39, 0.96)
    else:
        c0, c1, shield, key = (0.294, 0.310, 0.447), (0.184, 0.200, 0.314), (0.914, 0.914, 0.961), (0.294, 0.310, 0.447)

    pad = s * 10.0 / 256.0
    grad = cairo.LinearGradient(0.0, 0.0, s, s)
    grad.add_color_stop_rgb(0.0, *c0)
    grad.add_color_stop_rgb(1.0, *c1)
    _rrect(cr, pad, pad, s - 2 * pad, s - 2 * pad, s * 58.0 / 256.0)
    cr.set_source(grad)
    cr.fill()

    # shield
    cr.new_path()
    cr.move_to(*P(128, 40))
    cr.line_to(*P(200, 68))
    cr.line_to(*P(200, 124))
    cr.curve_to(*P(200, 168), *P(168, 198), *P(128, 214))
    cr.curve_to(*P(88, 198), *P(56, 168), *P(56, 124))
    cr.line_to(*P(56, 68))
    cr.close_path()
    cr.set_source_rgb(*shield)
    cr.fill()

    # keyhole
    cr.new_path()
    cr.arc(*P(128, 110), s * 18.0 / 256.0, 0.0, 2.0 * math.pi)
    cr.set_source_rgb(*key)
    cr.fill()
    kx, ky = P(120, 118)
    _rrect(cr, kx, ky, s * 16.0 / 256.0, s * 46.0 / 256.0, s * 8.0 / 256.0)
    cr.fill()

    # badge
    if state == "connected":
        cr.new_path()
        cr.arc(*P(198, 198), s * 36.0 / 256.0, 0.0, 2.0 * math.pi)
        cr.set_source_rgb(0.055, 0.055, 0.090)
        cr.fill()
        cr.new_path()
        cr.arc(*P(198, 198), s * 26.0 / 256.0, 0.0, 2.0 * math.pi)
        cr.set_source_rgb(0.184, 0.824, 0.478)
        cr.fill()
    elif state == "idle":
        cr.new_path()
        cr.arc(*P(198, 198), s * 36.0 / 256.0, 0.0, 2.0 * math.pi)
        cr.set_source_rgb(0.055, 0.055, 0.090)
        cr.fill()
        cr.new_path()
        cr.arc(*P(198, 198), s * 26.0 / 256.0, 0.0, 2.0 * math.pi)
        cr.set_source_rgb(0.486, 0.506, 0.600)
        cr.fill()


def _file_pixmaps(state: str):
    """Load the strawberry-elephant PNG icons as SNI IconPixmap data."""
    path = ICON_DIR / ICON_FILES.get(state, ICON_FILES["idle"])
    if not path.is_file():
        return None
    out = []
    for size in (32, 48, 64):
        try:
            pb = GdkPixbuf.Pixbuf.new_from_file_at_size(str(path), size, size)
        except Exception:
            return None
        if pb.get_width() != size or pb.get_height() != size:
            pb = pb.scale_simple(size, size, GdkPixbuf.InterpType.BILINEAR)
            if pb is None:
                return None
        pb = pb.add_alpha(False, 0, 0, 0)
        px = pb.get_pixels()
        stride = pb.get_rowstride()
        nch = pb.get_n_channels()
        buf = bytearray(size * size * 4)
        k = 0
        for y in range(size):
            row = y * stride
            for x in range(size):
                off = row + x * nch
                r, g, b = px[off], px[off + 1], px[off + 2]
                a = px[off + 3] if nch == 4 else 255
                buf[k] = a
                buf[k + 1] = r
                buf[k + 2] = g
                buf[k + 3] = b
                k += 4
        out.append((size, size, bytes(buf)))
    return out


def _pixmaps(state: str):
    """Return SNI IconPixmap data: [(w, h, ARGB32 big-endian bytes)]."""
    loaded = _file_pixmaps(state)
    if loaded:
        return loaded
    out = []
    for size in (32, 48, 64):
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
        cr = cairo.Context(surface)
        draw_icon(cr, size, state)
        surface.flush()
        raw = bytes(surface.get_data())
        stride = surface.get_stride()
        buf = bytearray(size * size * 4)
        k = 0
        for y in range(size):
            base = y * stride
            for x in range(size):
                off = base + x * 4
                b, g, r, a = raw[off], raw[off + 1], raw[off + 2], raw[off + 3]
                if a:
                    rr = min(255, (r * 255) // a)
                    gg = min(255, (g * 255) // a)
                    bb = min(255, (b * 255) // a)
                else:
                    rr = gg = bb = 0
                buf[k] = a
                buf[k + 1] = rr
                buf[k + 2] = gg
                buf[k + 3] = bb
                k += 4
        out.append((size, size, bytes(buf)))
    return out


# --------------------------------------------------------------------------
# tray icon
# --------------------------------------------------------------------------
class TrayIcon:
    """StatusNotifierItem with a DBusMenu. Callbacks run on the GLib main loop."""

    def __init__(self, app_id: str, icon_base: str, callbacks: dict, title="Dela3 VPN"):
        self.app_id = app_id
        self.icon_base = icon_base
        self.cb = callbacks
        self.bus_name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        self.conn: Gio.DBusConnection | None = None
        self._owner_id = 0
        self._watch_id = 0
        self._sni_reg = 0
        self._menu_reg = 0
        self._available = False
        self.rev = 1
        # dynamic state
        self.title = title
        self.description = ""
        self.icon_state = "idle"      # off | connected | idle
        self.status_line = "Disconnected"
        self.can_connect = True
        self.can_disconnect = False
        self._pix_cache: dict[str, list] = {}
        self._pix_var_cache: dict[str, GLib.Variant] = {}
        self._sni_ifaces = {}
        self._menu_ifaces = {}

    # -- lifecycle --------------------------------------------------------
    def start(self) -> bool:
        try:
            self.conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except GLib.Error:
            self.conn = None
            return False
        if self.conn is None:
            return False
        self._sni_ifaces = {i.name: i for i in Gio.DBusNodeInfo.new_for_xml(SNI_XML).interfaces}
        self._menu_ifaces = {i.name: i for i in Gio.DBusNodeInfo.new_for_xml(MENU_XML).interfaces}
        self._sni_reg = self.conn.register_object("/StatusNotifierItem", self._sni_ifaces["org.kde.StatusNotifierItem"],
                                                 self._on_sni_call, None, None)
        self._menu_reg = self.conn.register_object("/MenuBar", self._menu_ifaces["com.canonical.dbusmenu"],
                                                   self._on_menu_call, None, None)
        self._owner_id = Gio.bus_own_name_on_connection(self.conn, self.bus_name,
                                                        Gio.BusNameOwnerFlags.NONE, None, None)
        self._watch_id = Gio.bus_watch_name_on_connection(self.conn, WATCHER_NAME,
                                                          Gio.BusNameWatcherFlags.NONE,
                                                          self._on_watcher_appeared, self._on_watcher_vanished)
        return True

    def stop(self):
        if self._watch_id:
            Gio.bus_unwatch_name(self._watch_id)
            self._watch_id = 0
        if self._owner_id:
            Gio.bus_unown_name(self._owner_id)
            self._owner_id = 0
        if self.conn and self._sni_reg:
            try:
                self.conn.unregister_object(self._sni_reg)
            except Exception:
                pass
            self._sni_reg = 0
        if self.conn and self._menu_reg:
            try:
                self.conn.unregister_object(self._menu_reg)
            except Exception:
                pass
            self._menu_reg = 0

    @property
    def available(self) -> bool:
        return self._available

    # -- watcher ------------------------------------------------------------
    def _on_watcher_appeared(self, conn, name, owner):
        self._register()

    def _on_watcher_vanished(self, conn, name):
        self._available = False

    def _register(self):
        if not self.conn:
            return
        try:
            self.conn.call_sync(WATCHER_NAME, WATCHER_PATH, WATCHER_NAME, "RegisterStatusNotifierItem",
                                GLib.Variant("(s)", (self.bus_name,)), None,
                                Gio.DBusCallFlags.NONE, 2000, None)
            self._available = True
        except GLib.Error:
            self._available = False

    # -- state --------------------------------------------------------------
    def _icon_name(self) -> str:
        if self.icon_state == "connected":
            return f"{self.icon_base}-connected"
        if self.icon_state == "idle":
            return self.icon_base
        return f"{self.icon_base}-off"

    def _icon_pixmap(self):
        state = self.icon_state if self.icon_state in ("connected", "off") else "idle"
        if state not in self._pix_cache:
            self._pix_cache[state] = _pixmaps(state)
        return self._pix_cache[state]

    def _tooltip(self):
        # An empty tooltip keeps hover popups (which would only repeat the app
        # name) off the tray icon in every host.
        return ("", [], "", "")

    def update(self, *, icon_state=None, status_line=None, can_connect=None, can_disconnect=None):
        """Update tray appearance/menu and notify the host. Main thread only."""
        changed_icon = False
        if icon_state is not None and icon_state != self.icon_state:
            self.icon_state = icon_state
            changed_icon = True
        if status_line is not None:
            self.status_line = status_line
        if can_connect is not None:
            self.can_connect = bool(can_connect)
        if can_disconnect is not None:
            self.can_disconnect = bool(can_disconnect)
        self.rev += 1
        if not self.conn:
            return
        if changed_icon:
            self._emit_signal("/StatusNotifierItem", "org.kde.StatusNotifierItem", "NewIcon")
            self._emit_props({"IconName": GLib.Variant("s", self._icon_name()),
                              "IconPixmap": self._icon_pixmap_variant()})
        self._emit_signal("/MenuBar", "com.canonical.dbusmenu", "LayoutUpdated",
                          GLib.Variant("(ui)", (self.rev, 0)))

    def _icon_pixmap_variant(self):
        state = self.icon_state if self.icon_state in ("connected", "off") else "idle"
        var = self._pix_var_cache.get(state)
        if var is None:
            # Build the variant from raw serialized bytes. Letting PyGObject
            # convert bytes inside an (iiay) tuple is extremely slow.
            builder = GLib.VariantBuilder.new(GLib.VariantType.new("a(iiay)"))
            tuple_type = GLib.VariantType.new("(iiay)")
            for w, h, data in self._icon_pixmap():
                raw = struct.pack("<ii", w, h) + data
                pad = (-(len(raw) + 1)) % 8
                raw += b"\x00" * (1 + pad)
                builder.add_value(
                    GLib.Variant.new_from_bytes(tuple_type, GLib.Bytes.new(raw), False))
            var = builder.end()
            self._pix_var_cache[state] = var
        return var

    def _emit_signal(self, path, iface, signal, params=None):
        try:
            self.conn.emit_signal(None, path, iface, signal, params)
        except Exception:
            pass

    def _emit_props(self, props, path="/StatusNotifierItem"):
        try:
            self.conn.emit_signal(None, path, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                  GLib.Variant("(sa{sv}as)", ("org.kde.StatusNotifierItem", props, [])))
        except Exception:
            pass

    def _run(self, fn):
        GLib.idle_add(lambda: (fn() if callable(fn) else None) and False)

    # -- StatusNotifierItem properties ---------------------------------------
    def _sni_props(self):
        return {
            "Category": GLib.Variant("s", "ApplicationStatus"),
            "Id": GLib.Variant("s", "dela3-vpn"),
            "Title": GLib.Variant("s", self.title),
            "Status": GLib.Variant("s", "Active"),
            "WindowId": GLib.Variant("i", 0),
            "IconName": GLib.Variant("s", self._icon_name()),
            "IconPixmap": self._icon_pixmap_variant(),
            "OverlayIconName": GLib.Variant("s", ""),
            "OverlayIconPixmap": GLib.Variant("a(iiay)", []),
            "AttentionIconName": GLib.Variant("s", ""),
            "AttentionIconPixmap": GLib.Variant("a(iiay)", []),
            "AttentionMovieName": GLib.Variant("s", ""),
            "ToolTip": GLib.Variant("(sa(iiay)ss)", self._tooltip()),
            "ItemIsMenu": GLib.Variant("b", False),
            "Menu": GLib.Variant("o", "/MenuBar"),
        }

    def _on_sni_call(self, conn, sender, path, iface, method, params, inv):
        if iface == "org.freedesktop.DBus.Properties":
            try:
                if method == "Get":
                    iname, pname = params.unpack()
                    props = self._sni_props()
                    if pname not in props:
                        inv.return_error_literal(Gio.DBusError, Gio.DBusError.UNKNOWN_PROPERTY, f"No property {pname}")
                        return
                    inv.return_value(GLib.Variant("(v)", (props[pname],)))
                elif method == "GetAll":
                    inv.return_value(GLib.Variant("(a{sv})", (self._sni_props(),)))
                else:
                    inv.return_error_literal(Gio.DBusError, Gio.DBusError.NOT_SUPPORTED, "Read-only properties")
            except Exception as exc:  # noqa: BLE001
                inv.return_error_literal(Gio.DBusError, Gio.DBusError.FAILED, str(exc))
            return
        try:
            if method in ("Activate", "ContextMenu"):
                self._run(self.cb.get("show"))
                inv.return_value(None)
            elif method == "SecondaryActivate":
                self._run(self.cb.get("toggle"))
                inv.return_value(None)
            elif method == "Scroll":
                inv.return_value(None)
            else:
                inv.return_error_literal(Gio.DBusError, Gio.DBusError.UNKNOWN_METHOD, method)
        except Exception as exc:  # noqa: BLE001
            try:
                inv.return_error_literal(Gio.DBusError, Gio.DBusError.FAILED, str(exc))
            except Exception:
                pass

    # -- DBusMenu ------------------------------------------------------------
    def _menu_items(self):
        """Flat menu model: id -> (props dict of python values, children ids)."""
        items = {
            # Item 0 is the invisible root whose children are the menu entries.
            0: ({"children-display": "submenu"}, []),
            1: ({"label": f"Show {self.title}", "enabled": True, "visible": True, "type": "standard"}, []),
            2: ({"type": "separator", "visible": True}, []),
            3: ({"label": self.status_line, "enabled": False, "visible": True, "type": "standard"}, []),
            5: ({"label": "Connect", "enabled": bool(self.can_connect), "visible": True,
                 "type": "standard"}, []),
            6: ({"label": "Disconnect", "enabled": bool(self.can_disconnect), "visible": True,
                 "type": "standard"}, []),
            7: ({"type": "separator", "visible": True}, []),
            8: ({"label": "Settings", "enabled": True, "visible": True, "type": "standard"}, []),
            9: ({"label": f"Quit {self.title}", "enabled": True, "visible": True, "type": "standard"}, []),
        }
        children = {
            0: [1, 2, 3, 5, 6, 7, 8, 9],
        }
        return items, children

    def _activate_item(self, item_id):
        action = {1: "show", 5: "connect", 6: "disconnect", 8: "settings", 9: "quit"}.get(item_id)
        if action:
            self._run(self.cb.get(action))

    @staticmethod
    def _variant_props(props: dict) -> dict:
        return {k: GLib.Variant("s" if isinstance(v, str) else "b", v) for k, v in props.items()}

    def _layout_variant(self):
        items, children = self._menu_items()

        def build(item_id):
            props, _kids = items[item_id]
            kids = [build(k) for k in children.get(item_id, [])]
            vprops = self._variant_props(props)
            if kids or item_id == 0:
                vprops["children-display"] = GLib.Variant("s", "submenu")
            return GLib.Variant("(ia{sv}av)", (item_id, vprops, kids))

        return build(0)

    def _on_menu_call(self, conn, sender, path, iface, method, params, inv):
        if iface == "org.freedesktop.DBus.Properties":
            props = {
                "Version": GLib.Variant("u", 3),
                "TextDirection": GLib.Variant("s", "ltr"),
                "Status": GLib.Variant("s", "normal"),
                "IconThemePath": GLib.Variant("as", []),
            }
            try:
                if method == "Get":
                    _iname, pname = params.unpack()
                    if pname in props:
                        inv.return_value(GLib.Variant("(v)", (props[pname],)))
                    else:
                        inv.return_error_literal(Gio.DBusError, Gio.DBusError.UNKNOWN_PROPERTY, pname)
                elif method == "GetAll":
                    inv.return_value(GLib.Variant("(a{sv})", (props,)))
                else:
                    inv.return_error_literal(Gio.DBusError, Gio.DBusError.NOT_SUPPORTED, "Read-only")
            except Exception as exc:  # noqa: BLE001
                inv.return_error_literal(Gio.DBusError, Gio.DBusError.FAILED, str(exc))
            return
        try:
            if method == "GetLayout":
                parent_id, depth, _names = params.unpack()
                items, children = self._menu_items()
                if parent_id == 0:
                    layout = self._layout_variant()
                elif parent_id in items:
                    props, _ = items[parent_id]
                    layout = GLib.Variant("(ia{sv}av)", (parent_id, self._variant_props(props), []))
                else:
                    layout = GLib.Variant("(ia{sv}av)", (0, {"children-display": GLib.Variant("s", "submenu")}, []))
                # new_tuple keeps the layout's exact struct type; the generic
                # GLib.Variant constructor cannot nest a struct variant in "av".
                inv.return_value(GLib.Variant.new_tuple(GLib.Variant("u", self.rev), layout))
            elif method == "GetGroupProperties":
                ids, _names = params.unpack()
                items, _children = self._menu_items()
                if not ids:
                    ids = list(items.keys())
                out = [(i, self._variant_props(items[i][0])) for i in ids if i in items]
                inv.return_value(GLib.Variant("(a(ia{sv}))", (out,)))
            elif method == "GetProperty":
                item_id, name = params.unpack()
                items, _children = self._menu_items()
                if item_id in items and name in items[item_id][0]:
                    v = items[item_id][0][name]
                    vt = GLib.Variant("s" if isinstance(v, str) else "b", v)
                    inv.return_value(GLib.Variant("(v)", (vt,)))
                else:
                    inv.return_value(GLib.Variant("(v)", (GLib.Variant("s", ""),)))
            elif method == "Event":
                item_id, event_id, _data, _ts = params.unpack()
                if event_id == "clicked":
                    self._activate_item(item_id)
                inv.return_value(None)
            elif method == "EventGroup":
                events, = params.unpack()
                for ev in events:
                    try:
                        item_id, event_id = ev[0], ev[1]
                    except Exception:
                        continue
                    if event_id == "clicked":
                        self._activate_item(item_id)
                inv.return_value(GLib.Variant("(ai)", ([],)))
            elif method == "AboutToShow":
                inv.return_value(GLib.Variant("(b)", (True,)))
            elif method == "AboutToShowGroup":
                inv.return_value(GLib.Variant("(aiai)", ([], [])))
            else:
                inv.return_error_literal(Gio.DBusError, Gio.DBusError.UNKNOWN_METHOD, method)
        except Exception as exc:  # noqa: BLE001
            try:
                inv.return_error_literal(Gio.DBusError, Gio.DBusError.FAILED, str(exc))
            except Exception:
                pass


# --------------------------------------------------------------------------
# Windows notification-area icon (pystray)
# --------------------------------------------------------------------------
class WindowsTrayIcon:
    """Tray icon for Windows using pystray (which talks to the shell directly).

    Callbacks are marshalled onto the GLib main loop so they run on the same
    thread as the rest of the UI.
    """

    def __init__(self, app_id: str, icon_base: str, callbacks: dict, title="Dela3 VPN"):
        self.app_id = app_id
        self.icon_base = icon_base
        self.cb = callbacks
        self.title = title
        self.icon_state = "idle"
        self.status_line = "Disconnected"
        self.can_connect = True
        self.can_disconnect = False
        self._icon = None
        self._pystray = None
        self._Image = None
        self._available = False
        self._thread = None
        self._stopped = False

    def _icon_file(self, state: str) -> Path:
        name = {
            "connected": "io.github.dela3.Dela3Vpn-connected.png",
            "idle": "io.github.dela3.Dela3Vpn.png",
        }.get(state, "io.github.dela3.Dela3Vpn-off.png")
        return ICON_DIR / name

    def _load_image(self, state: str):
        path = self._icon_file(state)
        try:
            return self._Image.open(path).convert("RGBA").resize((64, 64))
        except Exception:
            return None

    def start(self) -> bool:
        if IS_WINDOWS is False:
            return False
        try:
            import pystray
            from PIL import Image
        except Exception:
            return False
        self._pystray = pystray
        self._Image = Image
        try:
            image = self._load_image("idle")
            if image is None:
                return False
            self._icon = pystray.Icon("dela3-vpn", image, title=self.title, menu=self._build_menu())
            self._thread = threading.Thread(target=self._run, name="dela3-tray", daemon=True)
            self._thread.start()
            self._available = True
            return True
        except Exception:
            self._icon = None
            return False

    def _run(self):
        try:
            self._icon.run()
        except Exception:
            self._available = False

    def _dispatch(self, action: str):
        fn = self.cb.get(action)
        if fn is None:
            return
        GLib.idle_add(lambda: (fn(), False)[1])

    def _build_menu(self):
        pystray = self._pystray
        Item = pystray.MenuItem
        return pystray.Menu(
            Item("Show", lambda *_: self._dispatch("show"), default=True),
            pystray.Menu.SEPARATOR,
            Item(lambda *_: self.status_line, None, enabled=False),
            Item("Connect", lambda *_: self._dispatch("connect"), enabled=lambda *_: bool(self.can_connect)),
            Item("Disconnect", lambda *_: self._dispatch("disconnect"), enabled=lambda *_: bool(self.can_disconnect)),
            pystray.Menu.SEPARATOR,
            Item("Settings", lambda *_: self._dispatch("settings")),
            Item("Quit", lambda *_: self._dispatch("quit")),
        )

    def stop(self):
        self._stopped = True
        self._available = False
        icon, self._icon = self._icon, None
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass

    @property
    def available(self) -> bool:
        return self._available

    def update(self, *, icon_state=None, status_line=None, can_connect=None, can_disconnect=None):
        changed_icon = False
        if icon_state is not None and icon_state != self.icon_state:
            self.icon_state = icon_state
            changed_icon = True
        if status_line is not None:
            self.status_line = status_line
        if can_connect is not None:
            self.can_connect = bool(can_connect)
        if can_disconnect is not None:
            self.can_disconnect = bool(can_disconnect)
        icon = self._icon
        if icon is None:
            return
        try:
            if changed_icon:
                image = self._load_image(self.icon_state)
                if image is not None:
                    icon.icon = image
            icon.title = self.title
            icon.update_menu()
        except Exception:
            pass


def create_tray(app_id: str, icon_base: str, callbacks: dict, title="Dela3 VPN"):
    """Build the tray icon for this platform."""
    if IS_WINDOWS:
        return WindowsTrayIcon(app_id, icon_base, callbacks, title=title)
    return TrayIcon(app_id, icon_base, callbacks, title=title)

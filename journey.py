"""Animated world-map view for the Dela3 VPN app.

The world strip fits the width of the map area. Selecting a destination
glides the view to that part of the world. Home is a clean triangle,
available locations are small triangles and the chosen destination is a
triangle that morphs into a rounded square when connected. While connecting
a paper plane glides along a curved arc. The map can be dragged to pan.

The land layer is painted once into a high resolution bitmap and only blitted
with a transform each frame, so panning, zooming and the animation stay cheap.
"""
from __future__ import annotations

import math
import time

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import GLib, Gtk, Pango, PangoCairo  # noqa: E402

import worldmap  # noqa: E402
import place as place_mod  # noqa: E402

LON_MIN, LON_MAX = -180.0, 180.0
LAT_MIN, LAT_MAX = -85.0, 85.0
LON_SPAN = LON_MAX - LON_MIN


def _merc(lat: float) -> float:
    """Web Mercator y for a latitude in degrees (clamped to the map band)."""
    lat = max(-85.0, min(85.0, float(lat)))
    return math.log(math.tan(math.pi / 4.0 + math.radians(lat) / 2.0))


def _lat_of_merc(y: float) -> float:
    return math.degrees(2.0 * math.atan(math.exp(y)) - math.pi / 2.0)


Y_MIN = _merc(LAT_MIN)
Y_MAX = _merc(LAT_MAX)
Y_SPAN = Y_MAX - Y_MIN
WORLD_H_OVER_W = Y_SPAN / (2.0 * math.pi)
MAX_ZOOM = 5.6
MAX_ZOOM_TOTAL = 7.5
MIN_ZOOM_TOTAL = 0.55
CAMERA_RATE = 6.0
CYCLE = 2.45
TRAVEL = 1.65
TOP_UI = 46.0
BOTTOM_UI = 172.0

ACCENT = (0.44, 0.39, 0.88)
ACCENT_LIGHT = (0.68, 0.64, 0.97)
TEAL = (0.30, 0.80, 0.70)
VIOLET = (0.555, 0.470, 0.995)
VIOLET_LIGHT = (0.725, 0.660, 1.0)
PREVIEW_ZOOM = 3.0
DEFAULT_WORLD_FACTOR = 1.16
PREVIEW_RATE = 2.6
PLANE_LIGHT = (0.955, 0.955, 0.990)
PLANE_SHADE = (0.74, 0.76, 0.93)


def _ease(u: float) -> float:
    u = min(1.0, max(0.0, u))
    return u * u * (3.0 - 2.0 * u)


def _norm(dx: float, dy: float):
    d = math.hypot(dx, dy)
    if d < 1e-6:
        return (1.0, 0.0)
    return (dx / d, dy / d)


def _wrap_lon(lon: float) -> float:
    lon = (lon + 180.0) % 360.0 - 180.0
    return lon


def _short_lon_delta(a: float, b: float) -> float:
    return ((b - a + 180.0) % 360.0) - 180.0


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _flag_emoji(code: str) -> str:
    code = (code or "").strip().upper()
    if code == "WARP":
        return "⚡"
    if len(code) == 2 and code.isalpha():
        return chr(0x1F1E6 + ord(code[0]) - 65) + chr(0x1F1E6 + ord(code[1]) - 65)
    return ""


def _rounded_rect(cr, x, y, w, h, r):
    r = min(r, w / 2.0, h / 2.0)
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2.0, 0.0)
    cr.arc(x + w - r, y + h - r, r, 0.0, math.pi / 2.0)
    cr.arc(x + r, y + h - r, r, math.pi / 2.0, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3.0 * math.pi / 2.0)
    cr.close_path()


class JourneyView(Gtk.DrawingArea):
    """World map with a smooth camera, route arc and paper plane animation."""

    def __init__(self):
        super().__init__()
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.set_size_request(320, 260)
        self.mode = "off"
        self.label = ""
        self.sub = ""
        self.dest_code = ""
        self.preview_code = ""
        self.preview_label = ""
        self.markers: list[str] = []
        self.place = place_mod.place_or_default(None)
        self._loc_names: dict[str, str] = {}
        self.on_marker_clicked = None
        self.on_zoom_changed = None
        self.zoom_scale = 1.0
        self._scroll_acc = 0.0
        self._conn_m = 0.0

        # Camera: centre in degrees and zoom relative to the full-width strip.
        self.view_zoom = None
        self.view_lon = 0.0
        self.view_lat = 12.0
        self._animating = False
        self._cam_rate = CAMERA_RATE

        # Free (dragged) view. While set, the camera stays where the user put it.
        self._free = False
        self._free_base_zoom = 1.0
        self._free_lon = 0.0
        self._free_lat = 12.0
        self._drag_start = None
        self._drag_marker = ""
        self._drag_moved = False
        self._drag_free = None

        self.p = 0.0
        self.t = 0.0
        self._t0 = 0.0
        self._last = None
        self._last_draw = -10.0
        self._arrived_at = -10.0
        self.active = True
        self._tick_id = None
        self._base = None
        self._base_key = None
        self._scene = None
        self._scene_key = None
        self._w = 0.0
        self._h = 0.0
        self._marker_hits: list[tuple[str, float, float]] = []
        self.set_draw_func(self._draw)
        self._install_pointer()
        self._ensure_tick()

    # -- state -----------------------------------------------------------
    def set_state(self, mode: str, label: str, sub: str = "", code: str | None = None):
        if mode not in ("off", "connecting", "connected", "error"):
            mode = "off"
        prev = self.mode
        new_code = self.dest_code if code is None else (code or "").upper()
        if new_code != self.dest_code:
            self._leave_free()
            self._cam_rate = CAMERA_RATE
            self.dest_code = new_code
            self._kick()
        if mode != prev:
            self._cam_rate = CAMERA_RATE
            if mode == "connecting":
                self._t0 = self.t
                self.p = 0.0
            elif mode == "connected":
                if prev != "connecting":
                    self.p = 1.0
                    self._arrived_at = -10.0
            elif mode in ("off", "error"):
                self.p = 0.0
                self._arrived_at = -10.0
            self.mode = mode
        self.label = label or ""
        self.sub = sub or ""
        self._kick()
        self.queue_draw()

    def set_markers(self, codes, names=None):
        codes = sorted({(c or "").upper() for c in (codes or []) if c and c != "REC"})
        if names:
            self._loc_names = {str(k).upper(): str(v) for k, v in names.items()}
        if codes != self.markers:
            self.markers = codes
            self.queue_draw()

    def set_place(self, place):
        new_place = place_mod.place_or_default(place)
        if new_place != self.place:
            self.place = new_place
            self._kick()
            self.queue_draw()

    def set_preview(self, code, label: str = ""):
        """Glide the map to a country being hovered in the list; empty clears it."""
        code = (code or "").upper()
        if code == self.dest_code:
            code = ""
        label = (label or "") if code else ""
        if code != self.preview_code or label != self.preview_label:
            if code and code != self.preview_code:
                self._leave_free()
                self._cam_rate = PREVIEW_RATE
            elif not code and self.preview_code:
                self._cam_rate = PREVIEW_RATE + 0.8
            self.preview_code = code
            self.preview_label = label
            self._kick()
            self.queue_draw()

    def set_zoom_scale(self, scale: float):
        scale = _clamp(float(scale), 0.6, 2.0)
        if abs(scale - self.zoom_scale) > 1e-3:
            self.zoom_scale = scale
            self._kick()
            self.queue_draw()

    def _leave_free(self):
        """Return to the animated camera, starting from the dragged view."""
        if not self._free:
            return
        self.view_zoom = _clamp(self._free_base_zoom * self.zoom_scale, MIN_ZOOM_TOTAL, MAX_ZOOM_TOTAL)
        self.view_lon = self._free_lon
        self.view_lat = self._free_lat
        self._free = False
        self._animating = True

    def reset_view(self):
        """Re-centre the map on the current target and restore the zoom."""
        self._leave_free()
        self.zoom_scale = 1.0
        self._cam_rate = CAMERA_RATE
        self._kick()
        self.queue_draw()

    def set_active(self, active: bool):
        active = bool(active)
        if active == self.active:
            return
        self.active = active
        self._last = None
        if active:
            self._ensure_tick()
            self.queue_draw()
        else:
            self._stop_tick()

    def _kick(self):
        self._animating = True

    def _ensure_tick(self):
        if self._tick_id is None and self.active:
            self._tick_id = GLib.timeout_add(16, self._on_tick)

    def _stop_tick(self):
        if self._tick_id is not None:
            GLib.source_remove(self._tick_id)
            self._tick_id = None

    def _schedule_tick(self, seconds):
        self._tick_id = GLib.timeout_add(max(16, int(seconds * 1000.0)), self._on_tick)

    # -- pointer (drag to pan, click markers, zoom) ------------------------
    def _install_pointer(self):
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_pointer_motion)
        motion.connect("leave", self._on_pointer_leave)
        self.add_controller(motion)
        drag = Gtk.GestureDrag.new()
        drag.set_button(1)
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", self._on_drag_end)
        self.add_controller(drag)
        scroll = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
        scroll.connect("scroll", self._on_scroll)
        self.add_controller(scroll)

    def _on_scroll(self, _controller, _dx, dy):
        self._scroll_acc += float(dy)
        if abs(self._scroll_acc) < 0.8:
            return True
        step = 0.18 if self._scroll_acc < 0 else -0.18
        self._scroll_acc = 0.0
        new_scale = _clamp(self.zoom_scale + step, 0.6, 2.0)
        if abs(new_scale - self.zoom_scale) > 1e-3:
            self.zoom_scale = new_scale
            self._kick()
            self.queue_draw()
            if callable(self.on_zoom_changed):
                self.on_zoom_changed(new_scale)
        return True

    def _marker_at(self, x, y):
        best_code = ""
        best_d = 13.0
        for code, mx, my in self._marker_hits:
            d = math.hypot(x - mx, y - my)
            if d < best_d:
                best_d = d
                best_code = code
        return best_code

    def _on_pointer_motion(self, _controller, x, y):
        if self._drag_start is not None:
            return
        self.set_cursor_from_name("pointer" if self._marker_at(x, y) else "grab")

    def _on_pointer_leave(self, _controller):
        if self._drag_start is not None:
            return
        self.set_cursor_from_name(None)

    def _on_drag_begin(self, _gesture, x, y):
        self._drag_start = (x, y)
        self._drag_moved = False
        self._drag_free = None
        self._drag_marker = self._marker_at(x, y)

    def _on_drag_update(self, _gesture, ox, oy):
        if self._drag_start is None:
            return
        if not self._drag_moved and math.hypot(ox, oy) < 4.0:
            return
        w, h = self._w, self._h
        if w < 80.0 or h < 80.0:
            return
        if not self._drag_moved:
            self._drag_moved = True
            if self._free:
                zoom = _clamp(self._free_base_zoom * self.zoom_scale, MIN_ZOOM_TOTAL, MAX_ZOOM_TOTAL)
                lon0, lat0 = self._free_lon, self._free_lat
            else:
                geo = self._layout(w, h)
                zoom = geo["zoom"]
                lon0, lat0 = geo["view_lon"], geo["view_lat"]
                self._free = True
                self._free_base_zoom = max(0.05, zoom / max(0.05, self.zoom_scale))
                self._free_lon, self._free_lat = lon0, lat0
                self._animating = False
            self._drag_free = (lon0, lat0, zoom)
            self.set_cursor_from_name("grabbing")
        lon0, lat0, z0 = self._drag_free
        bw = w
        bh = bw * WORLD_H_OVER_W
        lon = _wrap_lon(lon0 - ox / (bw * z0) * LON_SPAN)
        lat = _lat_of_merc(_merc(lat0) + oy / (bh * z0) * Y_SPAN)
        self._free_lon = lon
        self._free_lat = self._clamp_center(lat, z0, w, h)
        self.queue_draw()

    def _on_drag_end(self, _gesture, _ox, _oy):
        moved = self._drag_moved
        marker = self._drag_marker
        self._drag_start = None
        self._drag_marker = ""
        self._drag_moved = False
        self._drag_free = None
        self.set_cursor_from_name("grab")
        if not moved and marker and callable(self.on_marker_clicked):
            self.on_marker_clicked(marker)

    # -- camera ----------------------------------------------------------
    def _usable(self, h):
        usable_h = max(120.0, h - TOP_UI - BOTTOM_UI)
        return usable_h, TOP_UI + usable_h * 0.5

    def _cover_zoom(self, w, h):
        """Smallest zoom at which the land covers the full map height."""
        if w < 1.0:
            return MIN_ZOOM_TOTAL
        return max(MIN_ZOOM_TOTAL, (h / (w * WORLD_H_OVER_W)) * 1.002)

    def _clamp_center(self, lat, zoom, w, h):
        """Keep the viewport inside the mapped latitudes, so no edge shows."""
        bh = w * WORLD_H_OVER_W
        _usable_h, cy = self._usable(h)
        span = Y_SPAN / (bh * zoom)
        lo = Y_MIN + (h - cy) * span
        hi = Y_MAX - cy * span
        if lo >= hi:
            return _lat_of_merc((Y_MIN + Y_MAX) / 2.0)
        return _lat_of_merc(_clamp(_merc(lat), lo, hi))

    def _target_view(self, w, h):
        """Return (zoom, center_lon, center_lat) for the current selection."""
        usable_h, _cy = self._usable(h)
        bw = w
        bh = bw * WORLD_H_OVER_W
        center_lat_world = _lat_of_merc((Y_MIN + Y_MAX) / 2.0)
        cover = self._cover_zoom(w, h)

        if self.preview_code and self.preview_code in worldmap.LABELS:
            lon, lat, _name = worldmap.LABELS[self.preview_code]
            zoom = _clamp(PREVIEW_ZOOM * self.zoom_scale, cover, MAX_ZOOM_TOTAL)
            return zoom, _wrap_lon(lon), self._clamp_center(lat, zoom, w, h)

        code = self.dest_code
        if code and code in worldmap.LABELS:
            hlon, hlat = self.place["lon"], self.place["lat"]
            dlon, dlat, _n = worldmap.LABELS[code]
            delta_lon = _short_lon_delta(hlon, dlon)
            dx = delta_lon / LON_SPAN * bw
            dy = -(_merc(dlat) - _merc(hlat)) / Y_SPAN * bh
            usable_w = max(120.0, w * 0.58)
            route_h = max(60.0, usable_h * 0.52)
            zoom_x = usable_w / abs(dx) if abs(dx) > 2.0 else MAX_ZOOM
            zoom_y = route_h / abs(dy) if abs(dy) > 2.0 else MAX_ZOOM
            base_zoom = max(1.0, min(MAX_ZOOM, zoom_x, zoom_y))
            zoom = _clamp(base_zoom * self.zoom_scale, cover, MAX_ZOOM_TOTAL)
            center_lon = _wrap_lon(hlon + delta_lon / 2.0)
            center_lat = _lat_of_merc((_merc(hlat) + _merc(dlat)) / 2.0)
            return zoom, center_lon, self._clamp_center(center_lat, zoom, w, h)

        zoom = _clamp(DEFAULT_WORLD_FACTOR * self.zoom_scale, cover, cover * 1.6)
        return zoom, 0.0, self._clamp_center(center_lat_world, zoom, w, h)

    def _advance_camera(self, dt, w, h):
        if w < 80.0 or h < 80.0:
            return False
        tz, tlon, tlat = self._target_view(w, h)
        if self.view_zoom is None:
            self.view_zoom = tz
            self.view_lon = tlon
            self.view_lat = tlat
            self._animating = False
            return False
        if self._free or not self._animating:
            return False
        k = 1.0 - math.exp(-min(0.1, dt) * self._cam_rate)
        dlon = _short_lon_delta(self.view_lon, tlon)
        dlat = tlat - self.view_lat
        dz = tz - self.view_zoom
        self.view_lon = _wrap_lon(self.view_lon + dlon * k)
        self.view_lat += dlat * k
        self.view_zoom += dz * k
        done = (abs(dlon) < 0.06 and abs(dlat) < 0.06 and abs(dz) < 0.004)
        if done:
            self.view_zoom = tz
            self.view_lon = tlon
            self.view_lat = tlat
            self._animating = False
            return True
        return True

    # -- animation tick --------------------------------------------------
    def _on_tick(self):
        if not self.active:
            self._tick_id = None
            return False
        now = time.monotonic()
        if self._last is None:
            self._last = now
        dt = min(0.1, max(0.0, now - self._last))
        self._last = now
        self.t += dt
        w, h = self._w, self._h
        was_moving = self._animating
        moving = self._advance_camera(dt, w, h) if w > 80.0 and h > 80.0 else False
        mode = self.mode
        if mode == "connecting":
            u = (self.t - self._t0) % CYCLE
            self.p = min(1.0, u / TRAVEL)
            interval = 0.025
        elif mode == "connected":
            if self.p < 1.0:
                before = self.p
                self.p = min(1.0, self.p + dt * 2.3)
                if before < 1.0 <= self.p:
                    self._arrived_at = self.t
            interval = 0.05
        else:
            self.p = 0.0
            interval = 0.25
        target_m = 1.0 if mode == "connected" else 0.0
        morphing = False
        if self._conn_m != target_m:
            step = dt * 3.4
            if self._conn_m < target_m:
                self._conn_m = min(target_m, self._conn_m + step)
            else:
                self._conn_m = max(target_m, self._conn_m - step)
            morphing = self._conn_m != target_m
        if moving or was_moving or morphing:
            interval = 0.03
        self.queue_draw()
        self._schedule_tick(interval)
        return False

    # -- geometry --------------------------------------------------------
    def _layout(self, w, h):
        if self.view_zoom is None:
            self._advance_camera(0.0, w, h)
        cover = self._cover_zoom(w, h)
        if self._free:
            zoom = _clamp(self._free_base_zoom * self.zoom_scale, cover, MAX_ZOOM_TOTAL)
            vlon = self._free_lon
            vlat = self._clamp_center(self._free_lat, zoom, w, h)
        else:
            zoom = max(cover, self.view_zoom)
            vlon = self.view_lon
            vlat = self._clamp_center(self.view_lat, zoom, w, h)
        bw = w
        bh = bw * WORLD_H_OVER_W
        fx = (vlon - LON_MIN) / LON_SPAN * bw
        fy = (Y_MAX - _merc(vlat)) / Y_SPAN * bh
        usable_h, cy = self._usable(h)
        cx = w / 2.0

        def project(lon, lat):
            bxp = (lon - LON_MIN) / LON_SPAN * bw
            byp = (Y_MAX - _merc(lat)) / Y_SPAN * bh
            k = round((fx - bxp) / bw)
            return (cx + (bxp + k * bw - fx) * zoom, cy + (byp - fy) * zoom)

        # Repeat the world sideways just enough to cover the viewport.
        k_min = int(math.floor((fx - cx / zoom) / bw)) - 1
        k_max = int(math.ceil((fx + (w - cx) / zoom) / bw)) + 1
        tiles = list(range(k_min, k_max + 1))

        home = project(self.place["lon"], self.place["lat"])
        view_code = self.preview_code or self.dest_code
        dest = None
        if view_code and view_code in worldmap.LABELS:
            dlon, dlat, _name = worldmap.LABELS[view_code]
            dest = project(dlon, dlat)
        return {
            "w": w, "h": h, "zoom": zoom, "bw": bw, "bh": bh, "fx": fx, "fy": fy,
            "cx": cx, "cy": cy, "usable_h": usable_h, "tiles": tiles,
            "view_lon": vlon, "view_lat": vlat,
            "project": project, "home": home, "dest": dest, "view_code": view_code,
        }

    @staticmethod
    def _curve(home, dest, w, h):
        """A curved arc between home and destination (bowed even when vertical)."""
        ax, ay = home
        bx, by = dest
        dx, dy = bx - ax, by - ay
        dist = math.hypot(dx, dy)
        if dist < 1.0:
            return None
        midx, midy = (ax + bx) / 2.0, (ay + by) / 2.0
        verticality = abs(dy) / dist
        if verticality > 0.68:
            # Nearly vertical route: bow sideways so it reads as a curve.
            side = 1.0 if dx >= -dist * 0.10 else -1.0
            bow = dist * 0.46
            ctrl = (midx + side * bow, midy - abs(dy) * 0.08)
        else:
            up = max(34.0, dist * 0.42)
            ctrl = (midx + dx * 0.05, min(ay, by) - up)
        # Keep the arc inside the usable map area.
        cy_center = _clamp(ctrl[1], TOP_UI + 14.0, h - BOTTOM_UI - 20.0)
        ctrl = (_clamp(ctrl[0], 18.0, w - 18.0), cy_center)
        return {
            "ctrl": ctrl, "dist": dist,
            "home_park": (ax, ay),
            "dest_park": (bx, by),
        }

    @staticmethod
    def _bezier(p0, c, p1, u):
        v = 1.0 - u
        return (v * v * p0[0] + 2.0 * v * u * c[0] + u * u * p1[0],
                v * v * p0[1] + 2.0 * v * u * c[1] + u * u * p1[1])

    @staticmethod
    def _bezier_tan(p0, c, p1, u):
        return (2.0 * (1.0 - u) * (c[0] - p0[0]) + 2.0 * u * (p1[0] - c[0]),
                2.0 * (1.0 - u) * (c[1] - p0[1]) + 2.0 * u * (p1[1] - c[1]))

    # -- cached land bitmap ----------------------------------------------
    def _ensure_base(self, sf):
        key = (int(round(self._w)), sf)
        if self._base is not None and self._base_key == key:
            return
        bw = max(1.0, self._w)
        bh = bw * WORLD_H_OVER_W
        bres = max(2, int(round(sf * MAX_ZOOM)))
        pw, ph = max(1, int(math.ceil(bw * bres))), max(1, int(math.ceil(bh * bres)))
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, pw, ph)
        cr = cairo.Context(surf)
        cr.scale(bres, bres)
        self._paint_land(cr, bw, bh)
        surf.flush()
        self._base = surf
        self._base_bres = bres
        self._base_key = key

    @staticmethod
    def _paint_land(cr, bw, bh):
        land = (0.118, 0.132, 0.198)
        border = (0.190, 0.215, 0.315)

        def base_xy(lon, lat):
            return ((lon - LON_MIN) / LON_SPAN * bw,
                    (Y_MAX - _merc(lat)) / Y_SPAN * bh)

        for _code, rings in worldmap.COUNTRIES.items():
            cr.new_path()
            for ring in rings:
                first = True
                for lon, lat in ring:
                    x, y = base_xy(lon, lat)
                    if first:
                        cr.move_to(x, y)
                        first = False
                    else:
                        cr.line_to(x, y)
                cr.close_path()
            cr.set_source_rgb(*land)
            cr.fill_preserve()
            cr.set_source_rgba(*border, 0.85)
            cr.set_line_width(0.65)
            cr.stroke()

    # -- main draw -------------------------------------------------------
    def _render_scene(self, w, h, geo, sf, view_code, dest, route_active):
        pw = max(1, int(math.ceil(w * sf)))
        ph = max(1, int(math.ceil(h * sf)))
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, pw, ph)
        cr = cairo.Context(surf)
        cr.scale(sf, sf)

        # ---- ocean backdrop ----
        bg = cairo.LinearGradient(0.0, 0.0, 0.0, h)
        bg.add_color_stop_rgb(0.0, 0.058, 0.066, 0.104)
        bg.add_color_stop_rgb(0.55, 0.048, 0.054, 0.088)
        bg.add_color_stop_rgb(1.0, 0.036, 0.041, 0.070)
        cr.set_source(bg)
        cr.paint()

        # ---- land bitmap, repeated sideways so the map is seamless ----
        zoom = geo["zoom"]
        bw, bh = geo["bw"], geo["bh"]
        fx, fy = geo["fx"], geo["fy"]
        cx, cy = geo["cx"], geo["cy"]
        bres = self._base_bres
        cr.save()
        cr.rectangle(0.0, 0.0, w, h)
        cr.clip()
        for k in geo["tiles"]:
            cr.save()
            cr.translate(cx + (k * bw - fx) * zoom, cy - fy * zoom)
            cr.scale(zoom / bres, zoom / bres)
            cr.set_source_surface(self._base, 0.0, 0.0)
            cr.get_source().set_filter(cairo.FILTER_GOOD)
            cr.paint()
            cr.restore()
        cr.restore()

        # ---- highlighted country under the destination ----
        if view_code and view_code in worldmap.COUNTRIES:
            project = geo["project"]
            cr.new_path()
            for ring in worldmap.COUNTRIES[view_code]:
                first = True
                for lon, lat in ring:
                    x, y = project(lon, lat)
                    if first:
                        cr.move_to(x, y)
                        first = False
                    else:
                        cr.line_to(x, y)
                cr.close_path()
            cr.set_source_rgba(0.280, 0.255, 0.520, 0.80)
            cr.fill_preserve()
            cr.set_source_rgba(0.64, 0.58, 0.95, 0.95)
            cr.set_line_width(1.1)
            cr.stroke()

        # ---- bottom fade behind the cards ----
        fade_y = max(0.0, h - 150.0)
        fade = cairo.LinearGradient(0.0, fade_y, 0.0, h)
        fade.add_color_stop_rgba(0.0, 0.030, 0.034, 0.056, 0.0)
        fade.add_color_stop_rgba(1.0, 0.030, 0.034, 0.056, 0.82)
        cr.set_source(fade)
        cr.rectangle(0.0, fade_y, w, h - fade_y)
        cr.fill()
        surf.flush()
        return surf

    def _draw(self, _area, cr, width, height):
        w, h = float(width), float(height)
        if w < 80 or h < 80:
            return
        self._w, self._h = w, h
        self._advance_camera(0.0, w, h)
        geo = self._layout(w, h)
        sf = max(1, int(self.get_scale_factor()))
        self._ensure_base(sf)

        view_code = geo["view_code"]
        dest = geo["dest"]
        home = geo["home"]
        preview = bool(self.preview_code)
        has_route = dest is not None and not preview
        route_active = has_route and self.mode in ("connected", "connecting")

        # The ocean, land, country highlight and bottom fade change only when
        # the camera or destination changes. Paint them once into a cached
        # surface and just blit it on animation frames.
        scene_key = (int(round(w)), int(round(h)), sf,
                     round(geo["zoom"], 4), round(geo["view_lon"], 4), round(geo["view_lat"], 4),
                     view_code, route_active)
        if self._scene is None or self._scene_key != scene_key:
            self._scene = self._render_scene(w, h, geo, sf, view_code, dest, route_active)
            self._scene_key = scene_key
        cr.save()
        if sf != 1:
            cr.scale(1.0 / sf, 1.0 / sf)
        cr.set_source_surface(self._scene, 0.0, 0.0)
        cr.get_source().set_filter(cairo.FILTER_NEAREST if sf == 1 else cairo.FILTER_GOOD)
        cr.paint()
        cr.restore()

        # ---- location markers (small triangles) ----
        self._marker_hits = []
        home_x, home_y = home
        for code in self.markers:
            info = worldmap.LABELS.get(code)
            if not info:
                continue
            x, y = geo["project"](info[0], info[1])
            if not (-10.0 <= x <= w + 10.0 and -10.0 <= y <= h + 10.0):
                continue
            self._marker_hits.append((code, x, y))
            if code == view_code or math.hypot(x - home_x, y - home_y) < 7.5:
                continue
            r = 3.3
            cr.new_path()
            cr.move_to(x - r, y - r * 0.72)
            cr.line_to(x + r, y - r * 0.72)
            cr.line_to(x, y + r * 0.98)
            cr.close_path()
            cr.set_source_rgba(0.36, 0.34, 0.68, 0.62)
            cr.fill_preserve()
            cr.set_source_rgba(0.68, 0.65, 0.92, 0.50)
            cr.set_line_width(0.8)
            cr.set_line_join(cairo.LINE_JOIN_ROUND)
            cr.stroke()

        # ---- home marker (a clean triangle) ----
        self._paint_home(cr, home, has_route and self.mode == "connected")

        # ---- destination marker: triangle that becomes a rounded square ----
        arc = None
        if dest is not None:
            self._paint_pin(cr, dest, 0.0 if preview else self._conn_m, preview)
            if has_route:
                arc = self._curve(home, dest, w, h)

        t = self.t
        mode = self.mode
        if arc is not None:
            ctrl = arc["ctrl"]
            start = home
            end = dest
            connected = mode == "connected"
            connecting = mode == "connecting"

            def curve_points(u0=0.0, u1=1.0, steps=56):
                return [self._bezier(start, ctrl, end, u0 + (u1 - u0) * i / steps)
                        for i in range(steps + 1)]

            def stroke_points(pts):
                cr.new_path()
                cr.move_to(*pts[0])
                for pt in pts[1:]:
                    cr.line_to(*pt)

            def stroke_grad(pts, width, alpha):
                grad = cairo.LinearGradient(start[0], start[1], end[0], end[1])
                grad.add_color_stop_rgba(0.0, TEAL[0], TEAL[1], TEAL[2], alpha)
                grad.add_color_stop_rgba(0.55, 0.45, 0.55, 0.96, alpha)
                grad.add_color_stop_rgba(1.0, 0.63, 0.53, 0.98, alpha)
                stroke_points(pts)
                cr.set_source(grad)
                cr.set_line_width(width)
                cr.stroke()

            full_pts = curve_points()
            cr.save()
            cr.set_line_cap(cairo.LINE_CAP_ROUND)
            cr.set_line_join(cairo.LINE_JOIN_ROUND)
            dash = [4.4, 7.0]
            span = dash[0] + dash[1]
            flow = t * 11.0

            def violet_grad(alpha):
                grad = cairo.LinearGradient(start[0], start[1], end[0], end[1])
                grad.add_color_stop_rgba(0.0, VIOLET[0], VIOLET[1], VIOLET[2], alpha)
                grad.add_color_stop_rgba(1.0, VIOLET_LIGHT[0], VIOLET_LIGHT[1], VIOLET_LIGHT[2], alpha)
                return grad

            if connected:
                # Dashed violet route with a soft glow; dashes drift from home
                # toward the destination.
                cr.set_dash(dash, -(flow % span))
                for wd, al in ((12.0, 0.055), (7.5, 0.095), (4.6, 0.20)):
                    stroke_points(full_pts)
                    cr.set_source(violet_grad(al))
                    cr.set_line_width(wd)
                    cr.stroke()
                stroke_points(full_pts)
                cr.set_source(violet_grad(1.0))
                cr.set_line_width(2.9)
                cr.stroke()
                cr.set_dash([])
            elif connecting:
                # Faint dashed route all the way, with a glowing dashed trail
                # from home to the paper plane.
                cr.set_dash(dash, -(flow % span))
                stroke_points(full_pts)
                cr.set_source(violet_grad(0.30))
                cr.set_line_width(2.0)
                cr.stroke()
                p = _clamp(self.p, 0.02, 1.0)
                seg = curve_points(0.0, p, max(8, int(56 * p)))
                for wd, al in ((11.0, 0.09), (6.5, 0.18)):
                    stroke_points(seg)
                    cr.set_source(violet_grad(al))
                    cr.set_line_width(wd)
                    cr.stroke()
                stroke_points(seg)
                cr.set_source(violet_grad(1.0))
                cr.set_line_width(2.9)
                cr.stroke()
                cr.set_dash([])
            else:
                col = (0.90, 0.45, 0.48) if mode == "error" else (0.60, 0.60, 0.88)
                al = 0.50 if mode == "error" else 0.36
                stroke_points(full_pts)
                cr.set_source_rgba(*col, 0.07)
                cr.set_line_width(10.0)
                cr.stroke()
                stroke_points(full_pts)
                cr.set_source_rgba(*col, al)
                cr.set_line_width(1.8)
                cr.set_dash([2.0, 8.0], -t * 5.0)
                cr.stroke()
                cr.set_dash([])
            cr.restore()

            # markers sit on top so the path visibly joins them
            self._paint_home(cr, home, connected)
            self._paint_pin(cr, dest, 0.0 if preview else self._conn_m, preview)

            # paper plane: glides while connecting, finishes just after connect
            show_plane = connecting or (connected and self.p < 0.999)
            if show_plane:
                u = _ease(_clamp(self.p, 0.0, 1.0))
                gx, gy = self._bezier(start, ctrl, end, u)
                tx, ty = self._bezier_tan(start, ctrl, end, u)
                ang = math.atan2(ty, tx)
                cr.save()
                glow = cairo.RadialGradient(gx, gy, 0.5, gx, gy, 16.0)
                glow.add_color_stop_rgba(0.0, ACCENT_LIGHT[0], ACCENT_LIGHT[1], ACCENT_LIGHT[2], 0.28)
                glow.add_color_stop_rgba(1.0, ACCENT_LIGHT[0], ACCENT_LIGHT[1], ACCENT_LIGHT[2], 0.0)
                cr.set_source(glow)
                cr.new_path()
                cr.arc(gx, gy, 16.0, 0.0, 2.0 * math.pi)
                cr.fill()
                cr.translate(gx, gy)
                cr.rotate(ang + math.sin(t * 2.2) * 0.05)
                cr.scale(0.92, 0.92)
                self._draw_plane(cr)
                cr.restore()

    # -- map pieces ------------------------------------------------------
    def _paint_home(self, cr, home, connected):
        """The user's place: a clean filled triangle, no halo."""
        hx, hy = home
        r = 6.6

        def tri(ox, oy):
            cr.new_path()
            cr.move_to(ox - r, oy - r * 0.72)
            cr.line_to(ox + r, oy - r * 0.72)
            cr.line_to(ox, oy + r * 1.02)
            cr.close_path()

        tri(hx, hy + 1.4)
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.34)
        cr.fill()
        tri(hx, hy)
        if connected:
            cr.set_source_rgb(0.30, 0.78, 0.68)
        else:
            cr.set_source_rgb(0.58, 0.52, 1.0)
        cr.fill_preserve()
        cr.set_source_rgba(0.96, 0.96, 1.0, 0.95)
        cr.set_line_width(1.35)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.stroke()

    def _paint_pin(self, cr, dest, m, preview=False):
        """Destination marker: a triangle when selected that morphs into a
        rounded square when connected. ``m`` runs from 0 to 1. A hovered
        country in the list is shown as a dimmed triangle."""
        gx, gy = dest
        m = 0.0 if preview else _clamp(m, 0.0, 1.0)
        eased = _ease(m)
        tri_a = 1.0 - eased
        sq_a = eased

        r = 7.2

        if tri_a > 0.01:
            sc = 1.0 + 0.12 * eased
            cr.save()
            cr.translate(gx, gy)
            cr.scale(sc, sc)

            def tri(oy):
                cr.new_path()
                cr.move_to(-r, oy - r * 0.72)
                cr.line_to(r, oy - r * 0.72)
                cr.line_to(0.0, oy + r * 1.02)
                cr.close_path()

            tri(1.6)
            cr.set_source_rgba(0.0, 0.0, 0.0, 0.34 * tri_a)
            cr.fill()
            tri(0.0)
            if preview:
                fill = (0.33, 0.31, 0.62)
            else:
                fill = (0.46 + 0.04 * eased, 0.40 + 0.02 * eased, 0.92 + 0.06 * eased)
            cr.set_source_rgba(fill[0], fill[1], fill[2], 0.98 * tri_a)
            cr.fill_preserve()
            if preview:
                cr.set_source_rgba(0.78, 0.76, 0.99, 0.88 * tri_a)
                cr.set_line_width(1.3)
            else:
                cr.set_source_rgba(0.96, 0.96, 1.0, 0.95 * tri_a)
                cr.set_line_width(1.35)
            cr.set_line_join(cairo.LINE_JOIN_ROUND)
            cr.stroke()
            cr.restore()

        if sq_a > 0.01:
            half = 7.0 * (0.70 + 0.30 * eased) * (1.0 + 0.10 * math.sin(math.pi * m))
            size = half * 2.0
            radius = half * 0.42
            _rounded_rect(cr, gx - half, gy - half + 1.6, size, size, radius)
            cr.set_source_rgba(0.0, 0.0, 0.0, 0.35 * sq_a)
            cr.fill()
            _rounded_rect(cr, gx - half, gy - half, size, size, radius)
            cr.set_source_rgba(0.50, 0.42, 0.98, 0.98 * sq_a)
            cr.fill_preserve()
            cr.set_source_rgba(0.96, 0.96, 1.0, 0.95 * sq_a)
            cr.set_line_width(1.5)
            cr.stroke()

    def _paint_tag(self, cr, gx, gy, text, w, h, accent=False, above_pin=False):
        shown = text or ""
        if not shown:
            return
        layout = self._make_layout(cr, shown, 10.5, Pango.Weight.BOLD, 190.0)
        tw, th = layout.get_pixel_size()
        pw, ph = tw + 18.0, th + 8.0
        if above_pin:
            px = gx + 13.0
            py = gy - ph / 2.0
            if px + pw > w - 8.0:
                px = gx - 13.0 - pw
        else:
            px = gx - pw / 2.0
            py = gy - 26.0 if gy > 70.0 else gy + 14.0
        px = _clamp(px, 8.0, max(8.0, w - pw - 8.0))
        py = _clamp(py, 8.0, max(8.0, h - ph - 8.0))
        _rounded_rect(cr, px, py, pw, ph, ph / 2.0)
        if accent:
            cr.set_source_rgba(0.255, 0.225, 0.520, 0.95)
        else:
            cr.set_source_rgba(0.095, 0.105, 0.170, 0.95)
        cr.fill_preserve()
        cr.set_source_rgba(0.78, 0.76, 0.96, 0.42 if accent else 0.24)
        cr.set_line_width(0.8)
        cr.stroke()
        cr.move_to(px + 9.0, py + (ph - th) / 2.0)
        cr.set_source_rgba(0.96, 0.96, 1.0, 0.98)
        PangoCairo.show_layout(cr, layout)

    def _draw_plane(self, cr):
        # Upper wing (bright)
        cr.new_path()
        cr.move_to(12.0, 0.0)
        cr.line_to(-9.0, -7.2)
        cr.line_to(-4.0, 0.0)
        cr.close_path()
        cr.set_source_rgb(*PLANE_LIGHT)
        cr.fill_preserve()
        cr.set_source_rgba(0.10, 0.10, 0.22, 0.50)
        cr.set_line_width(0.7)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.stroke()

        # Lower wing (shaded)
        cr.new_path()
        cr.move_to(12.0, 0.0)
        cr.line_to(-4.0, 0.0)
        cr.line_to(-9.0, 7.2)
        cr.close_path()
        cr.set_source_rgb(*PLANE_SHADE)
        cr.fill_preserve()
        cr.set_source_rgba(0.10, 0.10, 0.22, 0.50)
        cr.set_line_width(0.7)
        cr.stroke()

        # Center fold
        cr.new_path()
        cr.move_to(12.0, 0.0)
        cr.line_to(-3.0, 0.0)
        cr.set_source_rgba(0.16, 0.16, 0.32, 0.45)
        cr.set_line_width(0.8)
        cr.stroke()

    # -- text helpers ------------------------------------------------------
    def _make_layout(self, cr, text, size, weight=Pango.Weight.BOLD, max_width=None):
        layout = PangoCairo.create_layout(cr)
        desc = Pango.FontDescription("Sans")
        desc.set_weight(weight)
        desc.set_absolute_size(size * Pango.SCALE)
        layout.set_font_description(desc)
        layout.set_text(text, -1)
        if max_width:
            layout.set_width(int(max_width * Pango.SCALE))
            layout.set_ellipsize(Pango.EllipsizeMode.END)
            layout.set_single_paragraph_mode(True)
        return layout

"""Small dropdown / context menu for pygame: submenus, check marks, shortcut hints, keyboard + mouse.

Items are dicts:
    {"label": "Bypass", "hint": "B", "checked": True, "action": callable}
    {"label": "Bands", "sub": [ ...items... ]}
    {"kind": "sep"}                       separator
    {"kind": "head", "label": "EQ"}       section title
    optional "enabled": False             greyed out, not selectable
Check marks and arrows are drawn as shapes (the UI font shows some symbols as empty boxes).
While open the menu is modal: it takes every mouse and key event.
"""
import pygame

BG, BORDER, SEL = (28, 30, 36), (90, 92, 100), (60, 62, 72)
TEXT, DIM, OFF, ACCENT = (230, 230, 232), (150, 152, 160), (105, 107, 114), (245, 185, 70)


class Menu:
    def __init__(self, scale=1.0):
        self.s = scale
        self.levels = []          # [{"items", "anchor"/"parent", "sel", "rect", "rows"}]
        self.tag = None           # who opened it (e.g. "bands") so buttons can show it as active

    @property
    def is_open(self):
        return bool(self.levels)

    def open(self, at, items, tag=None):
        """at: pygame.Rect (open below it, like a dropdown) or (x, y) (open there, like a context menu)."""
        # nothing pre-selected (like Windows menus): Enter right after opening must not fire anything
        self.levels = [{"items": items, "at": at, "sel": -1, "rect": None, "rows": []}]
        self.tag = tag

    def ui_key(self):
        """Changes whenever the menu would look different (open levels, selection, item lists)."""
        return self.tag, tuple((lv["sel"], id(lv["items"]), len(lv["items"])) for lv in self.levels)

    def close(self):
        self.levels, self.tag = [], None

    # ------------------------------------------------------------ helpers
    @staticmethod
    def _selectable(it):
        return it.get("kind", "item") == "item" and it.get("enabled", True)

    def _first(self, items, start, step):
        n = len(items)
        for k in range(n):
            i = (start + k * step) % n
            if self._selectable(items[i]):
                return i
        return -1

    def _open_sub(self, li, ri):
        it = self.levels[li]["items"][ri]
        sub = it["sub"]() if callable(it.get("sub")) else it.get("sub")
        del self.levels[li + 1:]
        if sub:
            self.levels.append({"items": sub, "parent": (li, ri), "sel": -1, "rect": None, "rows": []})

    def _activate(self, li, ri):
        it = self.levels[li]["items"][ri]
        if not self._selectable(it):
            return
        if it.get("sub"):
            self._open_sub(li, ri)
            self.levels[-1]["sel"] = self._first(self.levels[-1]["items"], 0, 1)
            return
        action = it.get("action")
        self.close()
        if action:
            action()

    def _hit(self, pos):
        for li in range(len(self.levels) - 1, -1, -1):        # deepest first (submenus are on top)
            lv = self.levels[li]
            if lv["rect"] and lv["rect"].collidepoint(pos):
                for r, ri in lv["rows"]:
                    if r.collidepoint(pos):
                        return li, ri
                return li, None
        return None

    # ------------------------------------------------------------ events
    def handle(self, ev):
        if not self.levels:
            return False
        if ev.type == pygame.MOUSEMOTION:
            hit = self._hit(ev.pos)
            if hit and hit[1] is not None:
                li, ri = hit
                self.levels[li]["sel"] = ri
                it = self.levels[li]["items"][ri]
                if it.get("sub") and self._selectable(it):
                    lv1 = self.levels[li + 1] if li + 1 < len(self.levels) else None
                    if not lv1 or lv1.get("parent") != (li, ri):
                        self._open_sub(li, ri)
                else:
                    del self.levels[li + 1:]
            return True
        if ev.type == pygame.MOUSEBUTTONDOWN:
            hit = self._hit(ev.pos)
            if hit is None:
                self.close()                                    # click outside closes
            elif hit[1] is not None and ev.button in (1, 3):
                self._activate(*hit)
            return True
        if ev.type == pygame.KEYDOWN:
            lv = self.levels[-1]
            items = lv["items"]
            if ev.key in (pygame.K_DOWN, pygame.K_UP):
                step = 1 if ev.key == pygame.K_DOWN else -1
                if lv["sel"] < 0:                                   # first arrow press: first / last item
                    start = 0 if step == 1 else len(items) - 1
                else:
                    start = (lv["sel"] + step) % len(items)
                lv["sel"] = self._first(items, start, step)
            elif ev.key in (pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_SPACE) and lv["sel"] >= 0:
                self._activate(len(self.levels) - 1, lv["sel"])
            elif ev.key == pygame.K_RIGHT and lv["sel"] >= 0 and items[lv["sel"]].get("sub"):
                self._activate(len(self.levels) - 1, lv["sel"])
            elif ev.key in (pygame.K_LEFT, pygame.K_ESCAPE, pygame.K_BACKSPACE):
                self.levels.pop()
                if not self.levels:
                    self.tag = None
            elif ev.key == pygame.K_F10:
                self.close()
            return True
        return ev.type in (pygame.MOUSEBUTTONUP, pygame.MOUSEWHEEL, pygame.TEXTINPUT)

    # ------------------------------------------------------------ drawing
    def draw(self, screen, font):
        s = self.s
        W, H = screen.get_size()
        pad, gap = 8 * s, 28 * s
        check_w, arrow_w = 22 * s, 16 * s
        rh, sep_h, head_h = font.get_height() + 10 * s, 9 * s, font.get_height() + 6 * s
        def height(its):
            return sum(sep_h if it.get("kind") == "sep" else head_h if it.get("kind") == "head" else rh for it in its)

        def width(its):
            lab_w = max((font.size(it.get("label", ""))[0] for it in its), default=0)
            hint_w = max((font.size(it.get("hint", ""))[0] for it in its if it.get("hint")), default=0)
            return int(pad * 2 + check_w + lab_w + (gap + hint_w if hint_w else 0) + arrow_w)

        for li, lv in enumerate(self.levels):
            items = lv["items"]
            # Too tall for the window: put the sections side by side (split before the 2nd section title).
            idx = list(range(len(items)))
            cols = [idx]
            if pad * 2 + height(items) > H - 8:
                heads = [i for i, it in enumerate(items) if it.get("kind") == "head"]
                if len(heads) >= 2:
                    k = heads[1]
                    left = [i for i in idx[:k] if not (i == k - 1 and items[i].get("kind") == "sep")]
                    cols = [left, idx[k:]]
            col_w = [width([items[i] for i in c]) for c in cols]
            w = sum(col_w)
            h = int(pad * 2 + max(height([items[i] for i in c]) for c in cols))
            # draw the level at natural size on its own surface (local coordinates) ...
            panel = pygame.Surface((w, h), pygame.SRCALPHA)
            pygame.draw.rect(panel, BG, (0, 0, w, h), border_radius=int(5 * s))
            pygame.draw.rect(panel, BORDER, (0, 0, w, h), 1, border_radius=int(5 * s))
            rows = []
            col_x = 0
            for ci, (col, cw) in enumerate(zip(cols, col_w)):
                if ci:                                             # divider between columns
                    pygame.draw.line(panel, (55, 57, 64), (col_x, pad), (col_x, h - pad))
                cy = pad
                for ri in col:
                    it = items[ri]
                    kind = it.get("kind", "item")
                    if kind == "sep":
                        pygame.draw.line(panel, (55, 57, 64), (col_x + pad, cy + sep_h / 2), (col_x + cw - pad, cy + sep_h / 2))
                        cy += sep_h
                        continue
                    if kind == "head":
                        t = font.render(it["label"].upper(), True, OFF)
                        panel.blit(t, (col_x + pad + 4 * s, cy + (head_h - t.get_height()) / 2 + 1))
                        cy += head_h
                        continue
                    r = pygame.Rect(int(col_x + 3), int(cy), int(cw - 6), int(rh))
                    rows.append((r, ri))
                    on = it.get("enabled", True)
                    if ri == lv["sel"] and on:
                        pygame.draw.rect(panel, SEL, r, border_radius=int(3 * s))
                    if it.get("checked"):
                        cx, ccy = col_x + pad + 3 * s, r.centery
                        pygame.draw.lines(panel, ACCENT if on else OFF, False,
                                          [(cx, ccy), (cx + 4 * s, ccy + 4 * s), (cx + 11 * s, ccy - 5 * s)], max(2, int(2 * s)))
                    t = font.render(it.get("label", ""), True, (ACCENT if it.get("checked") else TEXT) if on else OFF)
                    panel.blit(t, (col_x + pad + check_w, r.centery - t.get_height() / 2))
                    if it.get("hint"):
                        hnt = font.render(it["hint"], True, DIM if on else OFF)
                        panel.blit(hnt, (col_x + cw - pad - arrow_w - hnt.get_width(), r.centery - hnt.get_height() / 2))
                    if it.get("sub"):
                        ax, ay, a = col_x + cw - pad - 5 * s, r.centery, 4 * s
                        pygame.draw.polygon(panel, TEXT if on else OFF,
                                            [(ax - a / 2, ay - a), (ax - a / 2, ay + a), (ax + a / 2 + 1, ay)])
                    cy += rh
                col_x += cw

            # ... then shrink it if the window is too small, and place it
            k = min(1.0, (W - 4) / w, (H - 4) / h)
            if k < 1.0:
                panel = pygame.transform.smoothscale(panel, (max(1, int(w * k)), max(1, int(h * k))))
            pw_, ph_ = panel.get_size()
            if "at" in lv:
                at = lv["at"]
                if isinstance(at, pygame.Rect):
                    x, y = at.x, at.bottom + 4 * s
                    if y + ph_ > H and at.top - ph_ - 4 * s >= 0:
                        y = at.top - ph_ - 4 * s                   # no room below: open upwards
                else:
                    x, y = at
            else:
                pl, pr = lv["parent"]
                prect = self.levels[pl]["rect"]
                prow = next(r for r, i in self.levels[pl]["rows"] if i == pr)
                # next to the row's own column (a two-column menu must not be covered by its submenu)
                x, y = prow.right + 2 * s, prow.y - pad * k
                if x + pw_ > W:
                    x = prow.x - pw_ - 2 * s                      # no room on the right: open to the left
                    if x < 0:
                        x = prect.right - 2 * s if prect.right + pw_ <= W else 0
            x = int(max(0, min(x, W - pw_)))
            y = int(max(0, min(y, H - ph_)))
            shadow = pygame.Surface((pw_, ph_), pygame.SRCALPHA)
            shadow.fill((0, 0, 0, 90))
            screen.blit(shadow, (x + 4 * s, y + 4 * s))
            screen.blit(panel, (x, y))
            lv["rect"] = pygame.Rect(x, y, pw_, ph_)
            lv["rows"] = [(pygame.Rect(int(x + r.x * k), int(y + r.y * k), max(1, int(r.w * k)), max(1, int(r.h * k))), ri)
                          for r, ri in rows]

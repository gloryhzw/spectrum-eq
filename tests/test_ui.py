"""UI scenarios, run headless on the real app (see harness.py). Nothing appears on screen."""
import pygame
import pytest

from harness import run_ui, NotYet

K = pygame


# ------------------------------------------------------------------ parametric editing
def test_add_drag_wheel_type_and_hp():
    def add(c):
        return c.dblclick((c.ed.fx(1000), c.ed.fy(6)))

    def drag(c):
        c.expect(len(c.ed.eq["bands"]) == 1, "band added")
        return c.drag(c.band_pos(0), (c.ed.fx(3000), c.ed.fy(4)))

    def check_drag(c):
        b = c.ed.eq["bands"][0]
        c.expect(abs(b["g"] - 4) < 0.3, "dragged")
        assert abs(b["f"] - 3000) / 3000 < 0.03, b
        return c.wheel(c.band_pos(0), 3)

    def check_q_then_hp(c):
        c.expect(c.ed.eq["bands"][0]["q"] > 1.4, "Q raised")
        hp = (c.ed.fx(c.ed.eq["hp"]["f"]), c.ed.fy(0))
        return c.drag(hp, (c.ed.fx(40), c.ed.fy(0)))

    def hp_slope(c):
        c.expect(c.ed.eq["hp"]["on"], "HP on")
        return c.wheel((c.ed.fx(c.ed.eq["hp"]["f"]), c.ed.fy(0)), 1)

    def type_change(c):
        c.expect(c.ed.eq["hp"]["slope"] == 36, "slope 36")
        return c.click(c.band_pos(0)) + c.key(K.K_t)

    def check_file(c):
        c.expect(c.ed.eq["bands"][0]["type"] == "lowshelf", "type changed")
        txt = c.cfg()
        assert "hp 40" in txt or "hp 39" in txt, txt
        assert "lowshelf 3" in txt, txt
        assert "autopreamp 1" in txt

    run_ui([add, drag, check_drag, check_q_then_hp, hp_slope, type_change, check_file])


def test_right_click_deletes_band_and_turns_hp_off():
    def delete(c):
        return c.click(c.band_pos(0), button=3)

    def hp_off(c):
        c.expect(not c.ed.eq["bands"], "band deleted")
        return c.click((c.ed.fx(c.ed.eq["hp"]["f"]), c.ed.fy(0)), button=3)

    def check(c):
        c.expect(not c.ed.eq["hp"]["on"], "HP off")
        assert "hpoff" in c.cfg()

    run_ui([delete, hp_off, check], eq_text="hp 45 24\npeak 1000 3 1\n")


# ------------------------------------------------------------------ bypass / reset / undo / presets
def test_bypass_reset_undo():
    def bypass(c):
        return c.key(K.K_b)

    def reset(c):
        c.expect("bypass 1" in c.cfg(), "bypass written")
        return c.key(K.K_b) + c.key(K.K_0)

    def undo_by_button(c):
        c.expect(c.ed.eq["bands"] == [], "reset to flat")
        return c.click(c.button("reset"))              # button reads "Undo" now

    def reset_by_button(c):
        c.expect(len(c.ed.eq["bands"]) == 1, "undo restored the band")
        return c.click(c.button("reset"))

    def undo_by_key(c):
        c.expect(c.ed.eq["bands"] == [], "reset again")
        return c.key(K.K_0)

    def edit_ends_undo(c):
        c.expect(len(c.ed.eq["bands"]) == 1, "undo by key")
        return c.key(K.K_0) + c.dblclick((c.ed.fx(500), c.ed.fy(3))) + c.key(K.K_0)

    def check(c):
        # after an edit, 0 resets again instead of undoing to the old EQ
        c.expect(c.ed.eq["bands"] == [], "0 after an edit = reset, not undo")

    run_ui([bypass, reset, undo_by_button, reset_by_button, undo_by_key, edit_ends_undo, check],
           eq_text="peak 1000 3 1\n")


def test_presets_save_and_load():
    def save7(c):
        return c.key(K.K_7, pygame.KMOD_LCTRL)

    def load3(c):
        c.expect("7" in c.ed.presets, "preset 7 saved")
        return c.key(K.K_3)

    def load7(c):
        c.expect(c.ed.eq["hp"]["f"] == 25.0, "preset 3 = Bass +")
        return c.key(K.K_7)

    def check(c):
        c.expect(c.ed.eq["bands"] and c.ed.eq["bands"][0]["f"] == 2000.0, "preset 7 restored")

    run_ui([save7, load3, load7, check], eq_text="peak 2000 -3 2\n")


def test_hand_edited_file_is_reloaded():
    def edit_file(c):
        import eq_core
        eq_core.CFG_PATH.write_text("peak 500 5 1\nbypass 0\n")

    def check(c):
        c.expect(c.ed.eq["bands"] and c.ed.eq["bands"][0]["f"] == 500.0, "reloaded from disk")

    run_ui([edit_file, check])


# ------------------------------------------------------------------ engine states
def test_locked_without_engine():
    def check_locked(c):
        c.expect([a for _, a in c.ed.buttons] == ["engine"], "only the engine button")
        return c.key(K.K_b) + c.key(K.K_3) + c.dblclick((c.ed.fx(1000), c.ed.fy(5)))

    def nothing_changed(c):
        assert c.ed.eq["bypass"] is False and len(c.ed.eq["bands"]) == 1, c.ed.eq
        return c.click(c.button("engine"))

    def installed(c):
        c.expect(c.runs == ["install"], "install requested")

    run_ui([check_locked, nothing_changed, installed], eq_text="peak 1000 3 1\n",
           engine={"installed": False, "endpoints": [], "outdated": False})


def test_engine_button_update_and_uninstall_confirm():
    def outdated(c):
        c.expect(c.ed.engine_button()[0] == "Update engine")
        c.engine["outdated"] = False
        c.ed.last_check = 0

    def first_click(c):
        c.expect(c.ed.engine_button()[0] == "Engine on")
        return c.click(c.button("engine"))

    def second_click(c):
        c.expect(c.ed.engine_button()[0] == "Uninstall? click again")
        assert c.runs == []
        return c.click(c.button("engine"))

    def check(c):
        c.expect(c.runs == ["uninstall"])

    run_ui([outdated, first_click, second_click, check],
           engine={"installed": True, "endpoints": ["Test DAC"], "outdated": True})


# ------------------------------------------------------------------ band layouts
def test_band_picker_and_fixed_layout_editing():
    def open_picker(c):
        return c.click(c.button("layout"))

    def pick10(c):
        c.expect(c.menu.is_open and c.menu.tag == "bands")
        return c.click(c.menu_row("10 bands"))

    def drag_gain_only(c):
        c.expect(c.ed.eq["layout"] == 10 and len(c.ed.eq["bands"]) == 10)
        p = c.band_pos(5)                                   # 1 kHz
        return c.drag(p, (p[0] + 150, c.ed.fy(6)))

    def check_drag(c):
        b = c.ed.eq["bands"][5]
        c.expect(abs(b["g"] - 6) < 0.3, "gain moved")
        assert b["f"] == 1000.0, "fixed layout must keep the frequency"
        return c.key(K.K_RIGHT) + c.key(K.K_UP)

    def keyboard_to_31(c):
        c.expect(c.ed.sel == 6 and c.ed.eq["bands"][6]["g"] > c.ed.eq["bands"][5]["g"] - 99)
        return c.key(K.K_n) + c.key(K.K_UP) + c.key(K.K_RETURN)     # Up from nothing = last item

    def check31(c):
        c.expect(c.ed.eq["layout"] == 31, "31 bands")
        assert c.cfg().count("\npeak ") == 31
        g1k = [b["g"] for b in c.ed.eq["bands"] if b["f"] == 1000][0]
        assert g1k > 2, "the +6 dB edit carried into the 31-band layout"
        return c.key(K.K_n) + c.key(K.K_ESCAPE)

    def esc_closes(c):
        assert not c.menu.is_open
        return c.key(K.K_0)

    def undo(c):
        c.expect(c.ed.eq["layout"] == 10, "0 undid the switch back to the edited 10-band")

    run_ui([open_picker, pick10, drag_gain_only, check_drag, keyboard_to_31, check31, esc_closes, undo],
           eq_text="lowshelf 80 5 0.7\npeak 3000 -4 1.5\n")


# ------------------------------------------------------------------ main menu
def test_main_menu():
    def open_btn(c):
        return c.click(c.menu_button())

    def bands_sub(c):
        c.expect(c.menu.is_open and c.menu.tag == "main")
        return c.move(c.menu_row("Bands"))

    def pick5(c):
        return c.click(c.menu_row("5 bands"))

    def right_click(c):
        c.expect(c.ed.eq["layout"] == 5 and not c.menu.is_open)
        return c.click((c.ed.fx(300), c.ed.fy(-20)), button=3)

    def fps_sub(c):
        c.expect(c.menu.is_open, "context menu")
        return c.move(c.menu_row("Frame rate"))

    def pick15(c):
        return c.click(c.menu_row("15 fps"))

    def f10_enter_is_safe(c):
        c.expect(c.state().get("fps") == 15, "fps saved")
        return c.key(K.K_F10) + c.key(K.K_RETURN)

    def down_enter(c):
        assert c.menu.is_open and not c.ed.eq["bypass"], "Enter right after opening must do nothing"
        return c.key(K.K_DOWN) + c.key(K.K_RETURN)

    def presets(c):
        c.expect(c.ed.eq["bypass"], "Down, Enter = Bypass")
        return c.key(K.K_F10)

    def load_sub(c):
        return c.move(c.menu_row("Load preset"))

    def load3(c):
        return c.click(c.menu_row("3  Bass"))

    def line(c):
        c.expect(c.ed.eq["hp"]["f"] == 25.0, "preset 3 loaded")
        return c.key(K.K_F10)

    def line_click(c):
        return c.click(c.menu_row("Line graph"))

    def outside(c):
        c.expect(c.state().get("mode_line") is True, "line graph saved")
        return c.key(K.K_F10) + c.click((3, 3))

    def check(c):
        assert not c.menu.is_open
        c.shot("menu_done.png")

    run_ui([open_btn, bands_sub, pick5, right_click, fps_sub, pick15, f10_enter_is_safe, down_enter, presets,
            load_sub, load3, line, line_click, outside, check], state={"mode_line": False})


# ------------------------------------------------------------------ layout / robustness
@pytest.mark.parametrize("size", [(620, 420), (1300, 720), (2400, 1300)])
def test_sizes_and_help_render(size):
    def resize(c):
        pygame.display.set_mode(size, pygame.RESIZABLE)
        return [pygame.event.Event(pygame.VIDEORESIZE, {"w": size[0], "h": size[1], "size": size})]

    def helpkey(c):
        return c.key(K.K_h)

    def menu(c):
        c.shot(f"help_{size[0]}.png")
        return c.key(K.K_h) + c.key(K.K_F10)

    def check(c):
        c.expect(c.menu.is_open and c.menu.levels[0]["rect"] is not None, "menu drawn")
        r = c.menu.levels[0]["rect"]
        W, H = pygame.display.get_surface().get_size()
        assert r.left >= 0 and r.top >= 0 and r.right <= W and r.bottom <= H, (r, W, H)
        c.shot(f"menu_{size[0]}.png")

    run_ui([resize, helpkey, menu, check], eq_text="hp 45 24\npeak 1000 3 1\n")

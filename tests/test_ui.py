"""UI scenarios, run headless on the real app (see harness.py). Nothing appears on screen."""
import pygame
import pytest

from harness import run_ui, NotYet
import eq_core  # noqa: E402  (path set up by harness)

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
        txt = c.cfg()
        c.expect("\nbypass 1\n" in txt, "pure bypass written")
        assert "matchbypass" not in txt, "B must be a pure bypass by default"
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


def test_status_shows_the_preset_in_use():
    def load3(c):
        return c.key(K.K_3)

    def shown(c):
        c.expect("preset 3 Bass +" in c.ed.status()[0], "loaded preset in the status line")
        items = {i.get("label"): i for i in c.ed.menu_items(True, lambda: None) if i.get("label")}
        ticks = [i["label"] for i in items["Load preset"]["sub"]() if i.get("checked")]
        assert ticks == ["3  Bass +"], ticks
        return c.key(K.K_b)

    def bypassed(c):
        c.expect(c.ed.status()[0].startswith("EQ BYPASS") and "preset 3 Bass +" in c.ed.status()[0], "kept in bypass")
        return c.key(K.K_b)

    def restart_matches(c):
        import eq_core
        import eq_ui
        c.expect("lowshelf" in eq_core.CFG_PATH.read_text() and not c.ed.dirty, "preset written to eq.txt")
        ed = c.ed
        try:
            fresh = eq_ui.EqEditor(ed.fs, 1.0)               # a new start: knows only the file
        finally:
            c.ed = ed                                        # (the harness hooks every new editor)
        assert fresh.preset_label() == "preset 3 Bass +", fresh.preset_label()

    def edit(c):
        c.ed.eq["bands"][0]["g"] += 1.0
        c.ed.changed()

    def edited(c):
        c.expect("preset 3 Bass + (edited)" in c.ed.status()[0], "edited after a change")
        return c.key(K.K_0)

    def flat(c):
        c.expect("preset 1 Flat" in c.ed.status()[0], "reset = the Flat preset")

    run_ui([load3, shown, bypassed, restart_matches, edit, edited, flat], eq_text="peak 2000 -3 2\n")


def test_clip_meter_in_status():
    """The engine's stats.txt (fake here): clipping in the last minute turns the status line red."""
    import time as _t

    def stats(c, overs, src=0, peak=1.7, lock=None):
        import eq_core
        lock = lock or c.lock
        eq_core.CFG_PATH.with_name("stats.txt").write_text(
            f"lock {lock}\noversout {overs}\noversin {src}\npeakout {peak}\nrate 48000\nchannels 2\n")

    def new_stream(c):
        c.lock = int(_t.time() * 1000)
        stats(c, 0, peak=-3.0)

    def quiet(c):
        c.expect(c.ed.clip["lock"] == c.lock, "stats read")
        assert "CLIPPING" not in c.ed.status()[0] and c.ed.status()[1] != eq_ui_red(), c.ed.status()
        stats(c, 480)

    def clipping(c):
        c.expect("CLIPPING 480x in 1 min, peak 1.7 dB over" in c.ed.status()[0], "clipping shown")
        assert c.ed.status()[1] == eq_ui_red()
        stats(c, 0, lock=c.lock + 5000, peak=-2.0)         # next stream: its own count, from 0

    def next_stream(c):
        c.expect("CLIPPING" not in c.ed.status()[0], "a new stream starts from 0")
        stats(c, 900, src=900, lock=c.lock + 5000)

    def source(c):
        c.expect("(source already over)" in c.ed.status()[0], "overs that were already in the source")

    run_ui([new_stream, quiet, clipping, next_stream, source], eq_text="peak 2000 6 1\n", timeout=4)


def test_tray_menu_items_load_presets_and_bypass():
    def items(c):
        it = c.ed.tray_items()
        labels = [i.get("label") for i in it]
        assert "1  Flat" in labels and "Bypass EQ" in labels, labels
        next(i for i in it if i.get("label") == "3  Bass +")["action"]()          # as the tray would run it

    def bass(c):
        c.expect("preset 3 Bass +" in c.ed.status()[0], "preset 3 loaded from the tray")
        it = c.ed.tray_items()
        assert [i["label"] for i in it if i.get("checked")] == ["3  Bass +"]
        assert "preset 3 Bass +" in c.ed.tray_tip()
        next(i for i in it if i.get("label") == "Bypass EQ")["action"]()

    def bypassed(c):
        c.expect(c.ed.eq["bypass"] and "EQ BYPASS" in c.ed.tray_tip(), "bypass from the tray")
        assert next(i for i in c.ed.tray_items() if i.get("label") == "Bypass EQ")["checked"]

    run_ui([items, bass, bypassed], eq_text="peak 2000 -3 2\n")


def test_tray_menu_without_engine():
    def check(c):
        it = c.ed.tray_items()
        assert len(it) == 1 and not it[0]["enabled"], it
        assert "not installed" in c.ed.tray_tip()

    run_ui([check], engine={"installed": False, "endpoints": [], "outdated": False})


def eq_ui_red():
    import eq_ui
    return eq_ui.RED


def test_presets_edited_on_disk_are_reloaded():
    """Presets changed outside the app (by hand / another instance): loading one must use the new version."""
    def edit_presets(c):
        import json
        import eq_core
        eq = eq_core.parse("peak 650 0 3\n")
        eq_core.PRESET_FILE.write_text(json.dumps({"8": {"name": "Mine", "eq": eq}}), encoding="utf-8")

    def reloaded(c):
        c.expect("8" in c.ed.presets and c.ed.presets["8"]["name"] == "Mine", "presets re-read from disk")
        return c.key(K.K_8)

    def loaded_new(c):
        c.expect(c.ed.eq["bands"] and c.ed.eq["bands"][0]["g"] == 0.0, "the new preset 8 was loaded")
        c.expect("preset 8 Mine" in c.ed.status()[0], "and shown")

    run_ui([edit_presets, reloaded, loaded_new], eq_text="peak 2000 -3 2\n")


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
        c.expect(c.ed.engine_button()[0].startswith("Update engine"))       # "... to v1.5"
        c.engine["outdated"] = False
        c.ed.last_check = 0

    def first_click(c):
        lbl = c.ed.engine_button()[0]
        c.expect(lbl == "Engine on" or lbl.startswith("Engine v"))        # version when the DLL carries one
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


# ------------------------------------------------------------------ live spectrum on / off
def test_live_spectrum_off_closes_capture_and_keeps_eq():
    import gc
    import spectrum

    def caps():
        return [o for o in gc.get_objects() if isinstance(o, (spectrum.Capture, spectrum.NoCapture))]

    def off(c):
        return c.key(K.K_s)

    def check_off(c):
        c.expect(c.state().get("spectrum_on") is False, "off saved")
        live = [o for o in caps() if isinstance(o, spectrum.NoCapture)]
        assert live, "capture replaced by NoCapture (stream closed)"
        return c.key(K.K_b)                                  # EQ still works while off

    def eq_works(c):
        c.expect(c.ed.eq["bypass"], "bypass works with the spectrum off")
        return c.key(K.K_b) + c.key(K.K_s)

    def back_on(c):
        c.expect(c.state().get("spectrum_on") is True, "on saved")

    run_ui([off, check_off, eq_works, back_on], eq_text="peak 1000 3 1\n")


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


def _text(t):
    return [pygame.event.Event(pygame.TEXTINPUT, {"text": t})]


def test_rename_preset_with_f2_and_menu():
    def save2(c):
        return c.key(K.K_2, pygame.KMOD_LCTRL)

    def f2(c):
        c.expect("2" in c.ed.presets, "preset 2 saved")
        return c.key(K.K_F2)

    def typing(c):
        c.expect(c.ed.rename and c.ed.rename["slot"] == "2" and c.ed.rename_rects, "rename box drawn")
        assert c.ed.rename["text"] == "", "an unnamed slot starts empty"
        # keys that are shortcuts elsewhere (q = quit, b = bypass) are just text here
        return _text("Room q") + c.key(K.K_BACKSPACE) + c.key(K.K_BACKSPACE) + _text(" 房間b") + c.key(K.K_RETURN)

    def saved(c):
        c.expect(c.ed.rename is None, "closed by Enter")
        assert c.ed.presets["2"]["name"] == "Room 房間b", c.ed.presets["2"]["name"]
        assert not c.ed.eq["bypass"], "b typed in the box must not bypass"
        assert "preset 2 Room 房間b" in c.ed.status()[0], c.ed.status()[0]
        c.shot("rename_saved.png")
        return c.key(K.K_F2)

    def replace_then_cancel(c):
        c.expect(c.ed.rename and c.ed.rename["all"], "a named preset opens selected")
        return _text("Other") + c.key(K.K_ESCAPE)

    def cancelled(c):
        c.expect(c.ed.rename is None, "closed by Esc")
        assert c.ed.presets["2"]["name"] == "Room 房間b", "Esc keeps the old name"
        return c.key(K.K_F10)

    def menu_sub(c):
        return c.move(c.menu_row("Rename preset"))

    def pick3(c):
        return c.click(c.menu_row("3  Bass"))

    def box3(c):
        c.expect(c.ed.rename and c.ed.rename["slot"] == "3" and c.ed.rename_rects.get("save"), "box for preset 3")
        c.shot("rename_box.png")
        return _text("Deep") + c.click(c.ed.rename_rects["save"].center)

    def check(c):
        c.expect(c.ed.rename is None, "Save button")
        assert c.ed.presets["3"]["name"] == "Deep" and c.ed.presets["2"]["name"] == "Room 房間b"
        assert eq_core.load_presets()["3"]["name"] == "Deep", "written to the presets file"

    run_ui([save2, f2, typing, saved, replace_then_cancel, cancelled, menu_sub, pick3, box3, check],
           eq_text="peak 174 -10 5.21\n")


def test_per_speaker_band_with_l_key():
    def select(c):
        return c.click(c.band_pos(1))

    def to_l(c):
        c.expect(c.ed.sel == 1, "band 2 selected")
        assert c.ed.eq["bands"][1]["ch"] == "L" and c.ed.eq["bands"][0].get("ch") is None
        return c.key(K.K_l)

    def to_r(c):
        c.expect(c.ed.eq["bands"][1].get("ch") == "R", "L -> R")
        c.shot("per_speaker.png")
        return c.key(K.K_l)

    def to_both(c):
        c.expect("ch" not in c.ed.eq["bands"][1], "R -> both")
        assert not eq_core.is_split(c.ed.eq) and "split" not in c.ed.status()[0]
        return c.key(K.K_l)

    def written(c):
        c.expect(c.ed.eq["bands"][1].get("ch") == "L", "both -> L")
        c.expect("peak 62.0 -6.00 9.800 L" in eq_core.CFG_PATH.read_text(), "written to eq.txt")
        assert "L/R split" in c.ed.status()[0], c.ed.status()[0]
        c.ed.choose_layout(10)
        assert c.ed.eq["layout"] == 0 and c.ed.eq["bands"][1]["ch"] == "L", "graphic layouts refused for split EQs"
        return []

    run_ui([select, to_l, to_r, to_both, written], eq_text="peak 174 -10 5.21\npeak 62 -6 9.8 L\n")


def test_split_preset_warns_with_an_old_engine():
    def warn(c):
        txt, col = c.ed.status()
        assert "Update the EQ engine" in txt and col == eq_ui_red(), txt
        c.shot("split_old_engine.png")
        c.engine["outdated"] = False
        c.ed.engine = eq_core.engine_state()
        txt, _ = c.ed.status()
        assert "Update" not in txt and "L/R split" in txt, txt
        return []

    run_ui([warn], eq_text="peak 174 -10 5.21\npeak 62 -6 9.8 L\npeak 62 -3 9.8 R\n",
           engine={"installed": True, "endpoints": ["Test DAC"], "outdated": True})

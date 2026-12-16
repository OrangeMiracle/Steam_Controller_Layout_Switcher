"""Apply SwitcherSDL3's button timing changes to an unpacked SDL 3.4.18 tree."""

from pathlib import Path
import shutil
import sys


def patch(tree: Path) -> None:
    root = tree / "src" / "joystick"
    files = {
        name: (root / name).read_text(encoding="utf-8")
        for name in ("SDL_sysjoystick.h", "SDL_joystick.c", "SDL_gamepad.c")
    }

    def replace(name: str, old: str, new: str) -> None:
        if files[name].count(old) != 1:
            raise ValueError(f"Expected an unmodified SDL 3.4.18 source section in {name}: {old!r}")
        files[name] = files[name].replace(old, new)

    header = "SDL_sysjoystick.h"
    replace(header, "struct SDL_Joystick\n{", """// SwitcherSDL3 modification. One record per physical button on a matched device.
typedef struct SCS_Button
{
    Uint64 deadline;
    bool enabled;
    bool held;
} SCS_Button;

struct SDL_Joystick
{""")
    member = "    bool *buttons _guarded; // Current button states"
    replace(header, member, member + "\n    SCS_Button *scs _guarded;")

    joystick = "SDL_joystick.c"
    include = '#include "controller_type.h"'
    replace(joystick, include, include + '\n#include "scs_start_press.h"')
    alloc = "        joystick->buttons = (bool *)SDL_calloc(joystick->nbuttons, sizeof(*joystick->buttons));"
    replace(joystick, alloc, alloc + "\n        SCS_OpenButtons(joystick);")
    free = "        SDL_free(joystick->buttons);"
    replace(joystick, free, free + "\n        SDL_free(joystick->scs);")
    replace(joystick, """        if (button < joystick->nbuttons) {
            down = joystick->buttons[button];""", """        if (button >= 0 && button < joystick->nbuttons) {
            if (joystick->scs && joystick->scs[button].deadline) {
                SCS_ExpireButton(joystick, button, SDL_GetTicksNS());
            }
            down = joystick->buttons[button];""")
    replace(joystick, "        SDL_SendJoystickButton(timestamp, joystick, i, false);", """        if (joystick->scs && joystick->scs[i].enabled) {
            joystick->scs[i].held = false;
            joystick->scs[i].deadline = 0;
            SCS_PublishButton(timestamp, joystick, (Uint8)i, false);
        } else {
            SDL_SendJoystickButton(timestamp, joystick, i, false);
        }""")
    signature = "void SDL_SendJoystickButton(Uint64 timestamp, SDL_Joystick *joystick, Uint8 button, bool down)"
    start = files[joystick].index(signature)
    swap = files[joystick].index("    if (joystick->swap_face_buttons)", start)
    check = files[joystick].index("    // Make sure we're not getting garbage", swap)
    # Keep the normal face-button ordering and publish through SDL's own state/event code.
    original = files[joystick][start:check]
    publisher = files[joystick][start:swap].replace(signature, signature.replace(
        "void SDL_SendJoystickButton", "static void SCS_PublishButton"))
    replace(joystick, original, signature + """
{
    SDL_AssertJoysticksLocked();

""" + files[joystick][swap:check] + """    if (joystick->scs && button < joystick->nbuttons && joystick->scs[button].enabled) {
        SCS_PhysicalButton(timestamp, joystick, button, down);
    } else {
        SCS_PublishButton(timestamp, joystick, button, down);
    }
}

""" + publisher)
    update = "        joystick->driver->Update(joystick);"
    replace(joystick, update, update + "\n        SCS_UpdateButtons(joystick);")

    gamepad = "SDL_gamepad.c"
    anchor = "static void HandleJoystickButton(Uint64 timestamp, SDL_Gamepad *gamepad, int button, bool down)"
    replace(gamepad, anchor, """// SwitcherSDL3 modification. Match SDL_GetGamepadButton's OR across
// digital sources: an R4 pulse must not release a separately held R3.
static bool SCS_OtherSourceDown(SDL_Gamepad *gamepad, int source, SDL_GamepadButton target)
{
    SDL_Joystick *joy = gamepad->joystick;
    int i;
    if (!joy->scs || source < 0 || source >= joy->nbuttons) {
        return false;
    }
    for (i = 0; i < gamepad->num_bindings; ++i) {
        const SDL_GamepadBinding *b = &gamepad->bindings[i];
        if (b->input_type == SDL_GAMEPAD_BINDTYPE_BUTTON &&
            b->output_type == SDL_GAMEPAD_BINDTYPE_BUTTON && b->output.button == target) {
            const int other = b->input.button;
            if (other != source && other >= 0 && other < joy->nbuttons && joy->buttons[other] &&
                (joy->scs[source].enabled || joy->scs[other].enabled)) {
                return true;
            }
        }
    }
    return false;
}

""" + anchor)
    replace(gamepad, """            } else {
                SDL_SendGamepadButton(timestamp, gamepad, binding->output.button, down);""",
            """            } else if (!SCS_OtherSourceDown(gamepad, button, binding->output.button)) {
                SDL_SendGamepadButton(timestamp, gamepad, binding->output.button, down);""")

    for name, text in files.items():
        (root / name).write_text(text, encoding="utf-8", newline="\n")
    shutil.copyfile(Path(__file__).with_name("scs_start_press.h"), root / "scs_start_press.h")


if __name__ == "__main__":
    patch(Path(sys.argv[1]))

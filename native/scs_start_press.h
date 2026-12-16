/* SwitcherSDL3 modification for SDL 3.4.18. Included only by SDL_joystick.c.
 * The joystick lock protects all state. No timers, threads or device I/O. */

static void SCS_PublishButton(Uint64 timestamp, SDL_Joystick *joystick, Uint8 button, bool down);

static SDL_GUID SCS_MappingGUID(SDL_GUID id)
{
    // Keep bus, VID/PID, driver and subtype. Ignore name CRC and firmware.
    SDL_SetJoystickGUIDCRC(&id, 0);
    SDL_SetJoystickGUIDVersion(&id, 0);
    return id;
}

// Parse once per open. A malformed list leaves the whole device unmodified.
static void SCS_OpenButtons(SDL_Joystick *joystick)
{
    const char *p = SDL_getenv("SCS_START_PRESS");
    const SDL_GUID actual = SCS_MappingGUID(joystick->guid);
    bool enabled[256] = { false };
    bool matched = false;
    int i;

    if (!p || !*p) {
        return;
    }
    for (;;) {
        char text[33];
        SDL_GUID expected;
        bool applies;

        for (i = 0; i < 32; ++i) {
            if (!SDL_isxdigit(*p)) {
                return;
            }
            text[i] = *p++;
        }
        text[32] = '\0';
        if (*p++ != ':') {
            return;
        }
        expected = SCS_MappingGUID(SDL_StringToGUID(text));
        applies = SDL_memcmp(&actual, &expected, sizeof(actual)) == 0;
        for (;;) {
            int button = 0;
            if (*p++ != 'b' || !SDL_isdigit(*p)) {
                return;
            }
            do {
                button = 10 * button + (*p++ - '0');
                if (button > 255) {
                    return;
                }
            } while (SDL_isdigit(*p));
            if (applies && button < joystick->nbuttons) {
                enabled[button] = true;
                matched = true;
            }
            if (*p != ',') {
                break;
            }
            ++p;
        }
        if (!*p) {
            break;
        }
        if (*p++ != ';') {
            return;
        }
    }
    if (matched) {
        joystick->scs = (SCS_Button *)SDL_calloc(joystick->nbuttons, sizeof(SCS_Button));
        if (joystick->scs) {
            for (i = 0; i < joystick->nbuttons && i < 256; ++i) {
                joystick->scs[i].enabled = enabled[i];
            }
        }
    }
}

static void SCS_ExpireButton(SDL_Joystick *joystick, int button, Uint64 now)
{
    SCS_Button *state = &joystick->scs[button];
    if (state->deadline && now >= state->deadline) {
        // Clear before SDL_PushEvent, which can re-enter a polling function.
        state->deadline = 0;
        SCS_PublishButton(now, joystick, (Uint8)button, false);
    }
}

static void SCS_UpdateButtons(SDL_Joystick *joystick)
{
    if (joystick->scs) {
        const Uint64 now = SDL_GetTicksNS();
        int i;
        for (i = 0; i < joystick->nbuttons; ++i) {
            SCS_ExpireButton(joystick, i, now);
        }
    }
}

// Physical edges are separate from SDL's public (timed) button state.
static void SCS_PhysicalButton(Uint64 timestamp, SDL_Joystick *joystick, Uint8 button, bool down)
{
    SCS_Button *state = &joystick->scs[button];
    const Uint64 now = SDL_GetTicksNS();
    SCS_ExpireButton(joystick, button, now);
    if (state->held == down) {
        return;
    }
    state->held = down;
    if (!down) {
        return;
    }
    if (state->deadline) {
        // A distinct second edge inside 20 ms starts a fresh pulse.
        state->deadline = 0;
        SCS_PublishButton(timestamp, joystick, button, false);
    }
    state->deadline = now + SDL_MS_TO_NS(20);
    SCS_PublishButton(timestamp, joystick, button, true);
}

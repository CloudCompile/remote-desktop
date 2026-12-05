# Desktop browsers

The web client started as a phone-first shell: a floating toolbar over a
fullscreen canvas, top sheets, and a synthetic trackpad cursor. On a desktop
browser with a real pointer that chrome is in the way, so the client picks a
different shell before first paint.

## Which shell runs

`web/app/boot.js` decides before the first paint (it also sets the theme, so
nothing flashes):

```js
desk = matchMedia('(hover: hover) and (pointer: fine)').matches;
```

- `data-shell="desktop"` + `html.desktop` → docked toolbar, dialog menus.
- otherwise `data-shell="touch"` → the phone shell (overlay toolbar, top
  sheets, trackpad ring).

Override for testing or a stubborn device with `?shell=desktop` or
`?shell=touch`; the choice is per page load.

Touch hardware still works in the desktop shell: `touch.js` keeps its gesture
listeners, it just stops painting the cursor ring and stops creating the
floating soft-keyboard button.

## What the desktop shell changes

| Area | Touch shell | Desktop shell |
| --- | --- | --- |
| Toolbar | overlay over the canvas, auto-hides, `▲ Controls` handle | docked 64 px strip, canvas ends above it (`#screen{bottom:var(--dock)}`), never covers the desktop |
| Menus | top sheets sliding down, full width | centred dialogs, `min(700px,94vw)`, escape/backdrop closes |
| Rows in panels | labels wrap onto their own line | label on the left, control on the right, checkbox first |
| Pointer | synthetic trackpad ring | native pointer, no ring, hover states and `cursor:pointer` |
| Keys button | opens the soft keyboard bridge | opens the Keys palette (see below) |
| First run | three-card trackpad tour | no auto tour (copy exists if replayed) |
| Viewport default | `fit` (local scaling) | `remote`: the desktop is resized to the browser window |

The viewport default only applies when the user has not chosen a mode. An
automatic resize on load or on window resize yields to other connected
viewers; picking **Remote** in the Display panel forces it.

`targetSize()` uses the canvas host (`#screen`), not `#app`, so the reserved
dock is excluded from the desktop size. Desktop runs at 1× CSS pixels with a
3 Mpx budget (a phone keeps DPR ≤ 2 and 1.2 Mpx) — that keeps text native
instead of spending the link on pixels the window cannot show.

## Input

Mouse, wheel and right-click are noVNC's own handlers on the canvas, so they
work unchanged (mapping is `absX/absY`: `(client - canvas origin) / scale`).

Keyboard belongs to the canvas: noVNC grabs it at ServerInit, so keys reach the
remote only while the canvas is focused. The shell focuses it ~250 ms after
`connect`, and clicking the desktop re-focuses it. Clicking a panel, the dock
or **Keys → Release keyboard** blurs it, so typing stops going to the remote.

Some combinations never reach a page at all (`Ctrl+Alt+Del`, `Alt+Tab`, `Super`,
`Print Screen`). The Keys palette sends them as VNC key events through the same
keysym parser the mobile extra-keys use (`window.__touch.pressKeys`):

```
Ctrl+Alt+Del  Alt+Tab  Alt+F4  Super
Ctrl+Alt+←    Ctrl+Alt+→        Print Screen
Esc           Tab
```

`Ctrl+Shift+V` (or `Cmd+Shift+V`) pastes the *host* clipboard into the focused
remote window through `/api/paste`. Plain `Ctrl+V` is deliberately untouched:
copy/paste inside the remote desktop must keep using the remote clipboard.

## Verification

The desktop path is checked in a real browser over CDP:

```python
# headless Chrome, authenticated cookie, ?shell=desktop
p.eval("document.getElementById('bKeys').click()")          # palette opens
p.eval("document.querySelector('#keysGrid button').click()") # Ctrl+Alt+Del
p.send("Input.dispatchKeyEvent", type="keyDown", key="a", ...)  # arrives as keysym 97
```

Measured on a 1600×857 window: canvas 1600×792, framebuffer 1600×792, scale
1.0, `fb 1600×792 · on-screen 100% · aspect preserved · remote`.

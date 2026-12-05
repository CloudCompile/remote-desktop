# ADR-0009: A separate desktop shell next to the phone shell

- Status: accepted
- Date: 2026-11-17
- Deciders: the deployment's operator

## Context

The client was designed for phones: a floating toolbar over a fullscreen
canvas, sheets that drop from the top, a synthetic trackpad cursor, and a soft
keyboard bridge. All of that is wrong for a desktop browser with a mouse:

- The toolbar covered the bottom 60 px of the remote desktop, hid itself after
  six seconds and needed a `▲ Controls` handle to come back.
- A full-width sheet on a 1600 px window spreads four controls across the
  screen; rows that wrap onto two lines on a phone read as noise.
- The trackpad ring sat on top of the real pointer, and the Keys button opened
  a hidden `<textarea>` to summon an on-screen keyboard that already exists.
- Nothing could send `Ctrl+Alt+Del`, `Alt+Tab`, `Super` or `Print Screen`:
  the browser owns those combinations.
- The default `fit` viewport upscaled a 1520×776 framebuffer to 1600×857,
  softening text for no reason.

## Decision

Pick the shell before first paint from the pointer capabilities, and keep one
DOM:

```js
desk = matchMedia('(hover: hover) and (pointer: fine)').matches;
```

`html.desktop` (also `data-shell`) switches CSS only: a docked toolbar
(`#screen{bottom:var(--dock)}` reserves the strip, so nothing is covered),
centred dialog panels, label/control rows, hover states. JS branches in four
places: the desktop viewport default (`remote` instead of `fit`), the
`targetSize()` budget (1× CSS pixels, 3 Mpx), the Keys palette instead of the
soft keyboard, and skipping the auto tour. Everything else — handlers, polls,
ids, the touch layer — stays shared.

The keys the browser reserves are sent as VNC key events through the same
keysym parser the mobile extra-keys use, so there is one implementation of
"parse `Ctrl+Alt+T`".

## Consequences

- `?shell=desktop|touch` exists because capability queries are occasionally
  wrong (kiosk browsers, tablets with trackpad covers) and because it makes
  the desktop shell testable in headless Chrome.
- A desktop browser resizes the X session to its window by default. That is
  the point (native text, no letterbox), but it is a shared resource: an
  automatic resize yields to other viewers, only an explicit **Remote** pick
  forces it.
- Two shells mean two layouts to keep working. The guard is that the desktop
  rules are additive (`html.desktop …`) and the markup is untouched, so a
  phone still gets the exact phone shell.

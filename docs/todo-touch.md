# Touch & Drag-to-Scroll Panning TODO

> **Status (checked against commit 83ece9e): not implemented.** No drag-to-pan, inertia or fractional wheel accumulator exists.
> Stale details below: the Sources panel has been removed; the Storyline list is now the **left** panel; the Contact Sheet view is unreachable from the UI; line numbers are outdated.

## Problem Statement

On Windows touchscreens, panning the scrollable left and right panels does not work.

### Root Causes Found

1. **No pointer-drag pan bindings:** Tkinter/Tcl 8.6 on Windows ignores native `WM_POINTER` / `WM_GESTURE` touch-pan events on `Canvas` and `Treeview`, falling back to single-pointer mouse events (`<ButtonPress-1>`, `<B1-Motion>`, `<ButtonRelease-1>`). None of the scrollable panels currently bind drag-to-pan:
   - **Left panel (`Sources` — `self._src_canvas`)**: `app_ui.py:397` binds `<MouseWheel>` only, gated by `self._sources_hovering`. Touch interactions often do not fire `<Enter>` reliably before a swipe.
   - **Right panel (`Storyline groups` — `self._groups_canvas`)**: `app_ui.py:549` binds `<MouseWheel>` using a root-coordinate bounding-box check, with no drag-to-pan handler.
   - **Right panel (`Contact Sheet` — `ContactSheetView._canvas`)**: `contact_sheet_view.py:199` binds `<MouseWheel>` only, gated by `self._hovering`, with no drag-to-pan handler.
2. **Truncated precision-touchpad deltas:** All three `<MouseWheel>` handlers compute `int(-event.delta / 120)`. On Windows precision touchpads or high-resolution scroll devices, deltas smaller than `120` (e.g. `±24` or `±40`) truncate to `0` and are silently dropped.

## Recommended Implementation (Pure Tkinter, Zero New Dependencies)

Create a small reusable vertical pan/scroll controller (e.g. `touch_scroll.py` or a helper in `ui_theme.py`) and attach it to `_src_canvas`, `_groups_canvas`, and `ContactSheetView._canvas`:

- [ ] **Root-coordinate hit-testing:** Attach `<ButtonPress-1>`, `<B1-Motion>`, and `<ButtonRelease-1>` listeners via `bind_all(..., add="+")` (checking `event.x_root` / `event.y_root` against the target canvas screen rectangle) so dragging works over child cards and labels without relying on `<Enter>` / `<Leave>` hover state.
- [ ] **Tap vs. drag dead-zone (~8 px):** Track pointer start position (`event.y_root`). If vertical movement stays under `8 px`, allow normal card/button click behavior on release. Once movement crosses `8 px`, mark the gesture as an active pan and suppress child card click selection on release.
- [ ] **Skip interactive controls:** Ignore pan initiation on buttons/sliders/entries/scrollbars (`MaterialButton`, `tk.Scale`, `ttk.Combobox`, `tk.Entry`, `tk.Text`, `ttk.Scrollbar`) so tapping controls still works normally.
- [ ] **Smooth pixel panning:** Pan via `canvas.yview_moveto(...)` computed from `scrollregion` height and pixel delta.
- [ ] **Virtualized panel hook:** Support an optional `on_scroll` callback so `self._groups_canvas` calls `self._render_visible_storyline_groups()` continuously during drag/inertia.
- [ ] **Release inertia (flick-to-scroll):** Track recent pointer velocity and run a lightweight `after(16, ...)` momentum decay loop on release, canceling cleanly on the next pointer press or widget destroy.
- [ ] **Fractional `<MouseWheel>` accumulator:** Replace `int(-event.delta / 120)` with a float accumulator (and root-coordinate hit-testing instead of hover flags) so precision touchpads and smooth scrolling never drop small deltas.

## Alternative Considered

- **Win32 `WM_POINTER` / `WM_GESTURE` subclassing via `ctypes`:** Only required if true multi-touch (e.g. two-finger pinch-to-zoom) is needed. Much higher fragility because it hooks Tk's window procedure directly. Defer unless multi-touch gestures become a requirement.

## Verification Checklist

- [ ] Touch-drag and mouse-drag pan smoothly on Sources, Storyline groups, and Contact Sheet panels.
- [ ] Short taps (`< 8 px` movement) still select Source cards and trigger **Add to Timeline** / **↑ Storyboard** buttons.
- [ ] Drags (`>= 8 px`) do not accidentally select the underlying card on release.
- [ ] Storyline groups virtualized cards mount/unmount cleanly while dragging and during inertia decay.
- [ ] Precision touchpad slow scrolls move smoothly without dropped events.

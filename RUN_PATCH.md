# Run page patch

The Autopilot controls render into a `<div id="autopilot-panel">` placeholder that
the plugin's bundled `static/autopilot.js` fills in. RotorHazard's plugin API
doesn't (yet) expose a hook for injecting arbitrary HTML into core templates, so
one small addition is needed in `src/server/templates/run.html`.

## Applying

1. Open `src/server/templates/run.html`.
2. Locate the main timer block (`<div class="timer">` … `<div class="time-display">`)
   inside `<div id="main_panel">`, immediately followed by the
   `<!--Buttons for controlling the race-->` comment and `<div class="control-set">`.
3. Insert these three lines **between** the timer's closing `</div>` and the
   race-control buttons (see `run_patch/run_patch.html` for the exact context):

   ```html
   <!-- Autopilot plugin: automatic heat sequencing controls -->
   <div id="autopilot-panel"></div>
   <script type="text/javascript" src="/autopilot/autopilot.js?{{ serverInfo['release_version'] | urlencode }}"></script>
   ```

4. Restart the server.

The Autopilot panel now appears directly under the main race timer and above the
heat selector / Start / Stop buttons. Everything else (the Start/Pause/Stop/Start-now
controls, the timing fields, the countdown and status) is created by the plugin's
JavaScript and served from the plugin's own routes — no further template edits needed.

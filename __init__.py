'''
Autopilot Plugin — automatic heat sequencing for the Run page.

Adds Start / Pause / Stop controls plus three timing fields above the pilot
table on the Run page:

  * Time between groups   (autopilot's own pausable countdown between heats)
  * Start delay           (countdown before the race actually starts)
  * Post-finish delay      (hold time after a heat finishes before it is saved)

When started, the autopilot runs its OWN countdown of "time between groups".
When that countdown elapses it schedules the race through RotorHazard's standard
"schedule race" mechanism using ONLY the start delay; the server auto-stages and
starts the race. When the heat finishes it waits the post-finish delay, then Saves
(which also advances to the next heat) and begins the between-groups countdown for
the following group — repeating until there are no more heats.

Pause freezes the between-groups countdown; Resume continues it from where it left
off. "Start now" skips the remaining between-groups time and goes straight to the
start-delay staging.
'''

import logging
import os
import json
import time

import gevent
from flask import Blueprint, jsonify, make_response, request, send_file

from eventmanager import Evt
from FlaskAppObj import APP

logger = logging.getLogger(__name__)

PLUGIN_DIR  = os.path.dirname(os.path.realpath(__file__))
CONFIG_PATH = os.path.join(PLUGIN_DIR, 'autopilot_config.json')
STATIC_JS   = os.path.join(PLUGIN_DIR, 'static', 'autopilot.js')

# RaceStatus integers (must match RHRace.py)
RS_READY, RS_RACING, RS_DONE, RS_STAGING = 0, 1, 2, 3

DEFAULT_CONFIG = {
    'between_s':     30,   # time between groups (autopilot-owned countdown)
    'start_delay_s': 10,   # delay before start (passed to schedule race)
    'post_finish_s': 15,   # delay after finish before save
}


def initialize(rhapi):
    plugin = AutopilotPlugin(rhapi)
    plugin.setup()


class AutopilotPlugin:
    def __init__(self, rhapi):
        self._rhapi = rhapi
        self.config = dict(DEFAULT_CONFIG)

        # Sequence state
        self.enabled = False           # autopilot sequence running
        self._paused = False           # pause requested
        self._phase  = 'idle'          # idle | counting | waiting | racing | post_finish
        self._token  = 0               # invalidates stale greenlets on state change
        self._visited = set()          # heat ids already run this session

        # Timers
        self._count_remaining   = 0.0   # seconds left on the between-groups countdown
        self._start_target      = None  # epoch — staging (start-delay) countdown
        self._post_finish_target = None # epoch — post-finish hold

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------

    def setup(self):
        self._load_config()

        self._rhapi.events.on(Evt.RACE_START,  self._on_race_start)
        self._rhapi.events.on(Evt.RACE_FINISH, self._on_race_finish)
        self._rhapi.events.on(Evt.RACE_STOP,   self._on_race_stop)

        bp = Blueprint('autopilot_plugin', __name__)
        self._register_routes(bp)
        self._rhapi.ui.blueprint_add(bp)

        logger.info('Autopilot plugin initialised. Config: %s', self.config)

    # ------------------------------------------------------------------
    # Config persistence
    # ------------------------------------------------------------------

    def _load_config(self):
        try:
            with open(CONFIG_PATH, 'r', encoding='utf-8') as fh:
                data = json.load(fh)
            for key in DEFAULT_CONFIG:
                if key in data:
                    self.config[key] = max(0, float(data[key]))
        except FileNotFoundError:
            pass
        except Exception:
            logger.warning('Autopilot: could not read config, using defaults', exc_info=True)

    def _save_config(self):
        try:
            with open(CONFIG_PATH, 'w', encoding='utf-8') as fh:
                json.dump(self.config, fh, indent=2)
        except Exception:
            logger.warning('Autopilot: could not write config', exc_info=True)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _now():
        return time.time()

    def _with_ctx(self, fn):
        '''Run fn inside a Flask app context (needed from raw greenlets).'''
        with APP.app_context():
            return fn()

    def _race_status(self):
        try:
            return self._rhapi.race.status
        except Exception:
            return RS_READY

    def _current_heat_id(self):
        try:
            return self._rhapi.race.heat   # current_heat int / None — no DB access
        except Exception:
            return None

    def _heat_name(self, heat_id):
        if heat_id is None:
            return None
        try:
            heat = self._rhapi._racecontext.rhdata.get_heat(heat_id)
            return heat.display_name if heat else None
        except Exception:
            return None

    def _next_heat_name(self, current_id):
        '''Side-effect-free lookahead for display (does NOT advance anything).'''
        if current_id is None:
            return None
        try:
            rhdata = self._rhapi._racecontext.rhdata
            current = rhdata.get_heat(current_id)
            if not current:
                return None
            heats = [h for h in rhdata.get_heats()
                     if h.active and h.class_id == current.class_id]
            heats.sort(key=lambda h: h.order if h.order else 0)
            for idx, h in enumerate(heats):
                if h.id == current_id and idx + 1 < len(heats):
                    return heats[idx + 1].display_name
        except Exception:
            pass
        return None

    # ------------------------------------------------------------------
    # Sequence control
    # ------------------------------------------------------------------

    def _begin_count(self, seconds):
        '''Start the autopilot-owned between-groups countdown.'''
        self._token += 1
        token = self._token
        self._phase = 'counting'
        self._count_remaining = max(0.0, float(seconds))
        self._start_target = None
        self._post_finish_target = None
        logger.info('Autopilot: between-groups countdown %.0fs', self._count_remaining)
        if not self._paused:
            gevent.spawn(self._count_loop, token)

    def _count_loop(self, token):
        with APP.app_context():
            last = self._now()
            while True:
                gevent.sleep(0.2)
                if token != self._token or not self.enabled:
                    return
                now = self._now()
                if self._paused:
                    last = now
                    continue
                self._count_remaining -= (now - last)
                last = now
                if self._count_remaining <= 0:
                    self._count_remaining = 0.0
                    self._begin_staging()
                    return

    def _begin_staging(self):
        '''Between-groups countdown finished — schedule the race using the start delay.'''
        self._token += 1
        self._phase = 'waiting'
        self._count_remaining = 0.0
        sd = float(self.config['start_delay_s'])
        if sd < 1:
            self._start_target = self._now()
            self._with_ctx(lambda: self._rhapi.race.stage())
            logger.info('Autopilot: staging now (no start delay)')
        else:
            total = int(round(sd))
            m, s = divmod(total, 60)
            self._start_target = self._now() + total
            self._with_ctx(lambda: self._rhapi.race.schedule(s, m))
            logger.info('Autopilot: scheduled start in %d:%02d', m, s)

    def start(self):
        if self.enabled:
            return False, 'Autopilot already running'
        if self._race_status() != RS_READY:
            return False, 'Finish and clear the current race before starting autopilot'
        self.enabled = True
        self._paused = False
        self._visited = set()
        self._begin_count(self.config['between_s'])
        return True, 'Autopilot started'

    def start_now(self):
        if not self.enabled:
            return False, 'Autopilot is not running'
        if self._phase != 'counting':
            return False, 'No between-groups countdown to skip'
        self._paused = False
        self._begin_staging()
        return True, 'Starting now'

    def pause(self):
        if not self.enabled:
            return False, 'Autopilot is not running'
        if self._paused:
            return True, 'Already paused'
        self._paused = True
        if self._phase == 'counting':
            # Freeze the countdown: kill the loop; _count_remaining holds the value
            self._token += 1
        elif self._phase == 'waiting':
            # Cancel the pending scheduled start; resume re-stages immediately
            self._token += 1
            self._with_ctx(lambda: self._rhapi.race.schedule(None))
            self._phase = 'counting'
            self._count_remaining = 0.0
            self._start_target = None
        # racing / post_finish: flag remembered; honoured after the heat is saved
        return True, 'Autopilot paused'

    def resume(self):
        if not self.enabled:
            return False, 'Autopilot is not running'
        if not self._paused:
            return True, 'Not paused'
        self._paused = False
        if self._phase == 'counting':
            self._token += 1
            gevent.spawn(self._count_loop, self._token)
        return True, 'Autopilot resumed'

    def stop(self):
        was_waiting = (self._phase == 'waiting')
        self.enabled = False
        self._paused = False
        self._token += 1
        if was_waiting:
            self._with_ctx(lambda: self._rhapi.race.schedule(None))
        self._phase = 'idle'
        self._count_remaining = 0.0
        self._start_target = None
        self._post_finish_target = None
        return True, 'Autopilot stopped'

    def _enter_post_finish(self):
        pf = max(0, float(self.config['post_finish_s']))
        self._token += 1
        token = self._token
        self._phase = 'post_finish'
        self._start_target = None
        self._post_finish_target = self._now() + pf
        logger.info('Autopilot: heat finished, holding %.0fs before save', pf)
        gevent.spawn_later(pf, self._post_finish_fire, token)

    def _post_finish_fire(self, token):
        if token != self._token or not self.enabled:
            return
        self._with_ctx(lambda: self._do_save_and_advance(token))

    def _do_save_and_advance(self, token):
        prev_heat = self._current_heat_id()
        logger.info('Autopilot: saving heat %s', prev_heat)

        # Save current heat. RHRace.save() also auto-advances to the next heat,
        # but when stopping a running race that work is deferred (~0.5s, longer
        # if crossings are active), so we must WAIT for it rather than guess.
        self._rhapi.race.save()

        new_heat = prev_heat
        deadline = time.time() + 15
        while time.time() < deadline:
            gevent.sleep(0.3)
            if token != self._token or not self.enabled:
                return
            if self._race_status() == RS_READY:
                new_heat = self._current_heat_id()
                if new_heat != prev_heat:
                    break   # heat advanced and timer is ready

        if token != self._token or not self.enabled:
            return

        logger.info('Autopilot: advanced heat %s -> %s', prev_heat, new_heat)

        if new_heat is None or new_heat == prev_heat or new_heat in self._visited:
            self._finish_session()
            return

        if self._paused:
            # Hold before the next group; resume will start the countdown
            self._phase = 'counting'
            self._count_remaining = float(self.config['between_s'])
            self._start_target = None
            self._post_finish_target = None
            return

        self._begin_count(self.config['between_s'])

    def _finish_session(self):
        self.enabled = False
        self._paused = False
        self._phase = 'idle'
        self._count_remaining = 0.0
        self._start_target = None
        self._post_finish_target = None
        logger.info('Autopilot: all heats complete')
        try:
            self._rhapi.ui.message_notify('Autopilot: all heats complete')
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Event handlers
    # ------------------------------------------------------------------

    def _on_race_start(self, args):
        if not self.enabled:
            return
        self._phase = 'racing'
        self._start_target = None
        hid = self._current_heat_id()
        if hid is not None:
            self._visited.add(hid)
        logger.info('Autopilot: race started, heat %s -> racing', hid)

    def _on_race_finish(self, args):
        logger.info('Autopilot: RACE_FINISH (enabled=%s phase=%s)', self.enabled, self._phase)
        if self.enabled and self._phase == 'racing':
            self._enter_post_finish()

    def _on_race_stop(self, args):
        logger.info('Autopilot: RACE_STOP (enabled=%s phase=%s)', self.enabled, self._phase)
        if self.enabled and self._phase == 'racing':
            self._enter_post_finish()

    # ------------------------------------------------------------------
    # Status
    # ------------------------------------------------------------------

    def _reported_state(self):
        if not self.enabled or self._phase == 'idle':
            return 'idle'
        if self._paused and self._phase in ('counting', 'waiting'):
            return 'paused'
        return self._phase

    def _countdown(self):
        '''Return (kind, target_epoch_or_None, remaining_s) for the active timer.'''
        if self._phase == 'counting':
            rem = max(0.0, self._count_remaining)
            if self._paused:
                return 'next', None, rem
            return 'next', self._now() + rem, rem
        if self._phase == 'waiting' and self._start_target:
            return 'start', self._start_target, max(0.0, self._start_target - self._now())
        if self._phase == 'post_finish' and self._post_finish_target:
            return 'post', self._post_finish_target, max(0.0, self._post_finish_target - self._now())
        return None, None, 0.0

    def _status_dict(self):
        current_id = self._current_heat_id()
        kind, target, remaining = self._countdown()
        return {
            'enabled':             self.enabled,
            'paused':              self._paused,
            'state':               self._reported_state(),
            'config':              self.config,
            'race_status':         self._race_status(),
            'server_now':          self._now(),
            'countdown_kind':      kind,
            'countdown_target':    target,
            'countdown_remaining': remaining,
            'current_heat_name':   self._heat_name(current_id),
            'next_heat_name':      self._next_heat_name(current_id),
        }

    # ------------------------------------------------------------------
    # Routes
    # ------------------------------------------------------------------

    def _register_routes(self, bp):
        plugin = self

        @bp.route('/autopilot/autopilot.js')
        def autopilot_js():
            resp = make_response(send_file(STATIC_JS, mimetype='application/javascript'))
            resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
            resp.headers['Pragma']  = 'no-cache'
            resp.headers['Expires'] = '0'
            return resp

        @bp.route('/autopilot/api/status')
        def api_status():
            return jsonify(plugin._status_dict())

        @bp.route('/autopilot/api/config', methods=['POST'])
        def api_config():
            data = request.get_json(silent=True) or {}
            for key in DEFAULT_CONFIG:
                if key in data:
                    try:
                        plugin.config[key] = max(0, float(data[key]))
                    except (TypeError, ValueError):
                        return jsonify({'error': 'invalid value for ' + key}), 400
            plugin._save_config()
            return jsonify({'ok': True, 'config': plugin.config})

        def _action(fn):
            ok, msg = fn()
            status = plugin._status_dict()
            status['ok'] = ok
            status['message'] = msg
            return jsonify(status), (200 if ok else 400)

        @bp.route('/autopilot/api/start', methods=['POST'])
        def api_start():
            return _action(plugin.start)

        @bp.route('/autopilot/api/start_now', methods=['POST'])
        def api_start_now():
            return _action(plugin.start_now)

        @bp.route('/autopilot/api/pause', methods=['POST'])
        def api_pause():
            return _action(plugin.pause)

        @bp.route('/autopilot/api/resume', methods=['POST'])
        def api_resume():
            return _action(plugin.resume)

        @bp.route('/autopilot/api/stop', methods=['POST'])
        def api_stop():
            return _action(plugin.stop)

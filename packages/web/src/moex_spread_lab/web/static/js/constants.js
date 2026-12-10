/**
 * Canonical UI constants for moex-spread-lab (issue #401, slice 5).
 *
 * JavaScript cannot import the Python registry, so the browser layer keeps its
 * own single source of truth: every tunable threshold, layout bound, debounce,
 * progress ceiling, normalisation window and rounding rule used by the UI lives
 * here and is imported by name. Inline copies elsewhere are a defect — the
 * `scripts/check_magic_numbers.py` gate scans this directory and exempts only
 * this file.
 *
 * Naming: `UPPER_SNAKE` constants, grouped by topic (section banners below).
 * Each entry carries a `why:` comment in business language: what the number is
 * accountable for and, where knowable, where its value came from and why. It
 * must not reference code artifacts (no "function X", "module Y").
 *
 * The JavaScript counterparts of Python-side values are marked with the Python
 * constant they must stay equal to (see `moex_spread_lab.core.constants`).
 */

// ---------------------------------------------------------------------------
// Shared formatting & calendar basis
// ---------------------------------------------------------------------------
export const MS_PER_SECOND = 1000; // why: chart stamps are epoch seconds while the browser clock is epoch milliseconds; 1000 is the unit bridge, not a tunable.
export const PERCENT_BASE = 100; // why: percent is a fraction of 100; used for progress bars, split bounds and stochastic scaling.
export const CSV_MIME_TYPE = 'text/csv;charset=utf-8'; // why: comma-separated, UTF-8 labelled — what spreadsheet tools open a ledger export with without mangling Russian column text.

// ---------------------------------------------------------------------------
// Trading defaults & gates (mirror moex_spread_lab.core.constants)
// ---------------------------------------------------------------------------
export const DEFAULT_INITIAL_CAPITAL_RUB = 30000; // why: same paper-capital default as the server (30 000 ₽): small enough to cap first-loss exposure on a single spread pilot, large enough for a meaningful P&L signal.
export const DEFAULT_ENTRY_VOLUME_CAP_PERCENT = 5; // why: same default participation share as the server; one entry may consume at most five percent of its fill candle's reference volume.
export const DEFAULT_VALIDATION_PERCENT_MAX = 50; // why: a search may withhold at most half the history for out-of-sample validation; more would leave too little to fit on.

// ---------------------------------------------------------------------------
// Normalisation windows & model parameters (mirror the server-side math)
// ---------------------------------------------------------------------------
export const NORM_WINDOW_SHORT = 20; // why: ~one trading month of observations, the shortest window whose mean is still a recognisable "recent norm".
export const NORM_WINDOW_LONG = 60; // why: ~one trading quarter, the slowest window that still adapts within a regime; long enough to describe "normal" without swallowing a structural shift.
export const EMA_HALF_LIFE_SHORT = 10; // why: exponential smoothing with a ~10-observation half-life reacts in about two trading weeks — fast enough for regime turns, slow enough to ignore single ticks.
export const MAD_TO_SIGMA = 1.4826; // why: MAD scaled to a normal-equivalent standard deviation (1 / 0.6745); keeps robust z-scores on the same scale as plain sigma z-scores.
export const GARCH_ALPHA = 0.1; // why: weight on the latest squared shock in the volatility recursion; low enough that one outlier does not reset the regime.
export const GARCH_BETA = 0.85; // why: weight on the standing variance in the volatility recursion; persistence of ~0.95 keeps volatility clusters visible for days.
export const GARCH_OMEGA_FLOOR = 1e-10; // why: numerical floor on the variance recursion so a flat opening cannot divide by zero; not an economic quantity.
export const KALMAN_PROCESS_VARIANCE = 1e-4; // why: assumed level-random-walk variance for the local-level filter; a slow-drifting level (spread drifts in weeks, not days).
export const KALMAN_OBSERVATION_VARIANCE = 1e-2; // why: assumed observation noise for the local-level filter; about one percent noise keeps a single bad print from moving the level.
export const OU_MIN_OBSERVATIONS = 10; // why: fewest observations that still identify an AR(1) fit; below ~two trading weeks phi and half-life are noise.
export const OU_MIN_PAIRS = 9; // why: fewest adjacent observation pairs needed for the AR(1) regression slope; one fewer than the observation floor because pairing consumes one bar.
export const OU_MAX_PHI = 0.999; // why: |phi| at or above this is non-stationary (no mean reversion); the display then falls back to the window mean instead of an infinite equilibrium.
export const OU_DEGENERATE_PHI_EPSILON = 1e-6; // why: phi this close to one makes equilibrium a/(1-phi) explode; treated as degenerate and replaced by the window mean.
export const OLS_MIN_POINTS = 3; // why: a line needs three points before its trailing slope is worth trusting; two points would fit any two prints exactly.
export const STOCH_RANGE_MIN = 0; // why: stochastic position is reported on a bounded 0..100 scale where 0 is the window low.
export const STOCH_RANGE_MAX = 100; // why: 100 is the window high; the bounded scale makes "where inside the recent range" readable at a glance.
export const STOCH_NEUTRAL_MIDPOINT = 50; // why: a flat or too-short window has no position in its range, so it is reported as the neutral midpoint rather than faking an extreme.
export const GRID_SNAP_EPSILON = 1e-9; // why: tolerance for "this input sits on the parameter grid"; it mirrors the shared Python sizing tolerance (core GRID_SNAP_EPSILON) so a value the server accepts is never rejected by the form. A looser 1e-6 copy lived here until #402, unreferenced, while its comment claimed the values already agreed.

// ---------------------------------------------------------------------------
// Typography & price display
// ---------------------------------------------------------------------------
export const AXIS_FONT_SIZE_PX = 10; // why: smallest axis label that stays legible on the dense multi-pane layout without crowding the price scale.
export const PCT_MAX_FRACTION_DIGITS = 10; // why: percentage labels keep up to ten decimals so a tiny basis point difference is never silently rounded away.
export const PRICE_TICKS_SMALL_ABS = 100; // why: below 100 ₽ a quote needs four decimals to show its tick; above it four would only add noise.
export const PRICE_TICKS_LARGE_ABS = 10000; // why: above 10 000 ₽ a quote is shown whole-ruble; sub-ruble precision is below the instrument's tick there.
export const PRICE_DECIMALS_PRECISE = 4; // why: four decimals resolve a tick on sub-100 ₽ legs (FX futures quote in fractions of a kopeck).
export const PRICE_DECIMALS_STANDARD = 2; // why: two decimals is the ruble/kopeck convention for mid-priced legs and ruble P&L.
export const PRICE_DECIMALS_COARSE = 0; // why: whole rubles for large nominals and for the axis of the cumulative P&L panes.

// ---------------------------------------------------------------------------
// Chart layering & markers
// ---------------------------------------------------------------------------
export const CHART_FONT_COLOR = '#8ea3b6'; // why: axis text colour chosen for contrast against the dark pane background.
export const CHART_GRID_COLOR = '#1b2a3a'; // why: grid lines stay one step above the background so prices read against structure without the grid competing with the series.
export const CHART_BORDER_COLOR = '#293b4e'; // why: pane borders and price-scale frames; strong enough to separate panes, weak enough to ignore.
export const CHART_CROSSHAIR_VERT_COLOR = '#cfe3f2b3'; // why: the vertical crosshair is brighter than the horizontal one because time is the axis users track while reading a spread path.
export const CHART_CROSSHAIR_HORZ_COLOR = '#9bbbd499'; // why: the horizontal crosshair is dimmed so it does not cut across the price path it is measuring.
export const CHART_CROSSHAIR_LABEL_BG = '#2a4a63'; // why: the crosshair value chip uses a mid-tone background so the stamped price stays readable over both series and empty space.
export const CHART_ZERO_LINE_COLOR = '#3b5367'; // why: the zero reference line on funding and cumulative panes; marks break-even without implying a target.
export const CHART_LAST_TRADE_COLOR = '#88a1b5'; // why: the previous trade's path is drawn muted so it is readable as context but never mistaken for the live fit.
export const CHART_TRADE_WIN_COLOR = '#2f8f6a'; // why: volume bars and marks are tinted by the trade's realised result — green marks a profitable print.
export const CHART_TRADE_LOSS_COLOR = '#a24d47'; // why: red marks a losing print, so a day's outcome is visible before reading the ledger.
export const CHART_TRADE_FLAT_COLOR = '#d7e6f3'; // why: a flat (zero-P&L) print is neutral-toned so it is neither read as a win nor as a loss.
export const CHART_LINE_WIDTH_MAIN = 2; // why: the active spread path is drawn twice as thick as reference lines so the eye follows the tradeable series.
export const CHART_LINE_WIDTH_REFERENCE = 1; // why: overlay and reference lines stay hairline so they annotate without competing with the main path.
export const CHART_LINE_STYLE_SOLID = 0; // why: solid is the charting engine's identifier for a continuous series (the live fit).
export const CHART_LINE_STYLE_DASHED = 2; // why: dashed is the charting engine's identifier for a reference series (previous trade, liquidity rule, zero line).
export const CHART_MARKER_SIZE_SELECTED = 2; // why: a clicked trade's marker doubles in size so it stays identifiable after the tooltip closes.
export const CHART_MARKER_SIZE_DEFAULT = 1; // why: unselected trade markers keep the base size so the path stays legible when many trades print.
export const CHART_TRADE_LONG_DIRECTION = 1; // why: a long spread is marked upward (entry below the bar, exit above) so direction is readable without the tooltip.
export const CHART_TRADE_SHORT_DIRECTION = -1; // why: a short spread is marked in the mirrored direction; the sign is what places its markers on the opposite side.
export const CHART_PANE_ORDINAL_WITHOUT_FUNDING = 6; // why: the cumulative net pane is the sixth pane when no funding pane is shown; pane numbers are part of the reading order.
export const CHART_PANE_ORDINAL_WITH_FUNDING = 7; // why: adding the funding pane shifts the cumulative pane to seventh, keeping the ordinals sequential on screen.
export const CHART_TIME_SCALE_RIGHT_OFFSET = 3; // why: three empty bars of right margin keep the newest print off the pane edge so its marker is not clipped.
export const CHART_PRECISION_ZERO = 0; // why: volume, contract counts and whole-ruble axes carry no decimals.
export const CHART_MIN_MOVE_ONE = 1; // why: the smallest displayed step is one unit (one ruble, one contract, one percent) — finer steps would render as noise.
export const CHART_PRICE_FORMAT_PERCENT = 'percent'; // why: raw spread panes are read as a percentage of the far leg's notional, the unit the spread is quoted in.
export const CHART_PRICE_FORMAT_PRICE = 'price'; // why: normalised spread and ruble panes are read as prices, so the axis formats as a price series.
export const CHART_PRICE_FORMAT_VOLUME = 'volume'; // why: volume panes must format as quantities (thousands/millions), not as prices.
export const CHART_PRICE_FORMAT_CUSTOM = 'custom'; // why: ruble P&L panes need the project's own sign/formatting, so they use a custom formatter.
export const CHART_VOLUME_BASE_LEVEL = 0; // why: volume bars are drawn from a zero base; any other base would misstate relative size.
export const CHART_FUNDING_ZERO_PRICE = 0; // why: the break-even reference on the funding pane is zero charged / zero accrued.
export const CHART_DRAWDOWN_ZERO_PRICE = 0; // why: the cumulative pane's drawdown axis references a zero drawdown (a new peak).
export const CHART_PANE_ORDINAL_FREE_WITHOUT_FUNDING = 7; // why: the free-capital pane is the seventh pane when no funding pane is shown; pane numbers are part of the reading order.
export const CHART_PANE_ORDINAL_FREE_WITH_FUNDING = 8; // why: adding the funding pane shifts the free-capital pane to eighth, keeping the ordinals sequential on screen.
export const CHART_BASELINE_TYPE_PRICE = 'price'; // why: the free-capital series anchors its baseline at a fixed ruble level, the engine's 'price' base type.
export const CHART_FREE_CASH_BASE_LEVEL = 0; // why: free capital reads against zero — above the line is spendable cash, below is a cash deficit.
export const CHART_FREE_ABOVE_LINE_COLOR = '#70e1b9'; // why: matches COLORS.spread so positive free capital reads as the same account metric as the cumulative pane.
export const CHART_FREE_ABOVE_FILL_1 = '#70e1b966'; // why: a soft green tint near the line marks positive free capital without hiding the path.
export const CHART_FREE_ABOVE_FILL_2 = '#70e1b900'; // why: the positive fill fades to transparent at the zero baseline so the sign change stays visible.
export const CHART_FREE_BELOW_LINE_COLOR = '#f0928a'; // why: matches COLORS.loss so a deficit segment reads as underwater at a glance.
export const CHART_FREE_BELOW_FILL_1 = '#f0928a00'; // why: the deficit fill starts transparent at the zero baseline and grows downward.
export const CHART_FREE_BELOW_FILL_2 = '#f0928a66'; // why: the deficit area darkens toward the deepest shortfall so its size is readable at a glance.
export const CHART_CASH_SHORTFALL_TOLERANCE_RUB = 0.01; // why: free cash within a kopeck of zero is float noise, not an underwater episode — mirrors the replay's shortfall tolerance.
export const CHART_MS_PER_DAY = 86_400_000; // why: calendar span of an underwater episode is measured in whole days from its own timestamps.
export const CHART_TICK_MARK_YEAR = 0; // why: charting engine's tick-mark identifier for a year boundary; the year is shown alone when the axis steps by year.
export const CHART_TICK_MARK_MONTH = 1; // why: tick-mark identifier for a month boundary; the label carries month and year so a quarterly view stays orientable.
export const TIP_CURSOR_OFFSET_X_PX = 16; // why: horizontal gap between the crosshair and the tooltip so the tooltip never covers the point being read.
export const TIP_CURSOR_OFFSET_Y_PX = 8; // why: vertical gap below the crosshair; same reason — the measured print must stay visible.
export const TIP_EDGE_MARGIN_PX = 8; // why: minimum gap from the pane edge, so a tooltip at the boundary keeps a readable frame.
export const TIP_EDGE_MARGIN_Y_PX = 4; // why: tighter vertical margin than horizontal — vertical space is scarcer across stacked panes.
export const LEGEND_MIN_SERIES_FOR_TOGGLE = 1; // why: a pane legend becomes interactive as soon as it lists more than the single primary series, i.e. there is something to toggle.
export const CHART_PANE_HEADER_TOP_MARGIN = 0.16; // why: top headroom inside each pane's vertical scale so plotted curves clear the overlaid pane title and legend.
export const CHART_PANE_BOTTOM_MARGIN = 0.08; // why: gentle bottom breathing room so series troughs and markers do not sit flush against the pane separator.
export const CHART_PANE_STRETCH_COMPACT = 1; // why: baseline vertical share for supporting leg, volume, funding and free-capital panes.
export const CHART_PANE_STRETCH_CUMULATIVE = 1.25; // why: extra vertical share for the cumulative P&L and drawdown pane so two overlaid curves stay separable.
export const CHART_PANE_STRETCH_RAW_SPREAD = 1.5; // why: taller vertical share for the raw spread pane so entry/exit markers and signal bands stay legible.
export const CHART_PANE_STRETCH_SPREAD = 2; // why: largest vertical share for the primary spread pane where trade markers and normalized regimes are inspected first.
export const CHART_SEPARATOR_HOVER_COLOR = '#70e1b933'; // why: subtle accent highlight on pane dividers when hovered so draggable boundaries are discoverable without visual noise.
export const CHART_STAGE_MIN_HEIGHT_BASE_PX = 360; // why: floor height of the multi-pane stage when only a few panes are open so even a narrow viewport shows readable curves.
export const CHART_STAGE_MIN_HEIGHT_PER_PANE_PX = 115; // why: minimum vertical budget per visible pane so opening seven or eight panes scrolls the container rather than cramping series below ~115 px.

// ---------------------------------------------------------------------------
// Refetch debounce & schedule delays
// ---------------------------------------------------------------------------
export const SCHEDULE_DELAY_MS = 90; // why: after a picker click, wait ~0.1 s so a double click or an arrow-key run collapses into one proof request.
export const GROUP_EDIT_DELAY_MS = 220; // why: typing in a shared group parameter waits ~0.2 s so the plateau profile is recomputed once per pause, not per keystroke.
export const GROUP_BLUR_DELAY_MS = 140; // why: leaving a field fires slightly sooner than typing — the edit is finished, so the refetch need not wait as long.
export const STRATEGY_SWITCH_DELAY_MS = 100; // why: a strategy switch restores its form first and re-runs after ~0.1 s, so the user sees their own parameters before the request starts.
export const GROUP_PROFILE_DELAY_MS = 140; // why: the group traffic-light waits for the checked set to settle before asking for a profile; re-checking boxes in a row costs one request.
export const WINDOW_READINGS_DELAY_MS = 220; // why: window readings already cache by request, so a longer settle window collapses a multi-window open into one batched call.
export const COPY_FEEDBACK_MS = 160; // why: a completed progress bar stays visible for ~0.15 s so the user registers that the run finished rather than seeing it blink.
export const OBJECT_URL_REVOKE_MS = 1000; // why: a CSV download's object URL is revoked one second after the click — long enough for the browser to start the download, short enough not to hold the blob.

// ---------------------------------------------------------------------------
// Progress-channel pacing & ceilings
// ---------------------------------------------------------------------------
export const PROGRESS_TICK_FAST_MS = 80; // why: the eased progress bar redraws ~12 times a second; faster is imperceptible, slower looks like a stall.
export const PROGRESS_TICK_IDLE_MS = 250; // why: an indeterminate "waiting" bar only needs to animate elapsed time, so four redraws a second is enough.
export const PROGRESS_PERCENT_MIN = 0; // why: progress is clamped at its lower bound — a channel can never report a negative share.
export const PROGRESS_PERCENT_MAX = 100; // why: progress is clamped at completion; over-reporting would show more than the finished bar.
export const PROGRESS_INDETERMINATE_OPACITY = 0.4; // why: an indeterminate bar is dimmed so it is not read as a precise completion level.
export const PROGRESS_FAST_RESERVE_PCT = 8; // why: the first eighth of the window run is shown as elapsed instantly — the request is acknowledged before any work is reported.
export const PROGRESS_CHART_PREPARE_CEIL_PCT = 32; // why: preparation (load history, build series) is deliberately capped at a third of the bar; the fit itself owns the rest.
export const PROGRESS_CHART_RUN_CEIL_PCT = 56; // why: the fit stage stops at 56% because the stability pass afterwards still has to be reported.
export const PROGRESS_CHART_TAU_MS = 900; // why: the eased bar reaches roughly two-thirds of the remaining distance in ~1 s; matches how long a single-window fit takes.
export const PROGRESS_CHART_PLATEAU_CEIL_PCT = 98; // why: the stability pass tops the bar at 98% — the last two points are reserved for the rendered result.
export const PROGRESS_PLATEAU_IDLE_TAU_MS = 0; // why: once the stability pass has its own streamed percentage, the bar follows it directly instead of easing.
export const PROGRESS_BOOT_TOOLS_PCT = 74; // why: catalog loading is reported as three quarters done when the instrument list starts building, the slowest boot step.
export const PROGRESS_BOOT_TOOLS_CEIL_PCT = 78; // why: building the picker leaves the remaining boot steps (preferences, chart scope) their own headroom.
export const PROGRESS_BOOT_TOOLS_TAU_MS = 200; // why: the boot bar advances quickly between steps; a short ease avoids a jumpy jump between them.
export const PROGRESS_SEARCH_PREPARE_FLOOR_PCT = 2; // why: the search bar starts at 2% so the user sees the click registered before search preparation is reported.
export const PROGRESS_SEARCH_PREPARE_CEIL_PCT = 11; // why: Search preparation is capped at ~10% — the trial sweep is the long part and must own most of the bar.
export const PROGRESS_SEARCH_PREPARE_TAU_MS = 1500; // why: preparation can take several seconds, so the eased bar spreads motion over 1.5 s instead of stalling.
export const PROGRESS_SEARCH_PREPARE_HOLD_PCT = 10; // why: the preparation stage is displayed as 10% complete once it finishes, immediately before the sweep starts.
export const PROGRESS_SEARCH_CEIL_PCT = 88; // why: the trial sweep stops at 88% — fitting the chosen parameters and redrawing still have to happen.
export const PROGRESS_SEARCH_REPEAT_CEIL_PCT = 12; // why: a repeated preparation after exclusions restarts just above the first stage, so the bar does not appear to move backwards.
export const PROGRESS_SEARCH_REPEAT_TAU_MS = 1200; // why: the second preparation is shorter than the first; a slightly faster ease keeps the bar honest.
export const PROGRESS_SEARCH_FINAL_PCT = 99; // why: the bar parks at 99% while the chart and summary redraw; 100% is reserved for a completed render.
export const PROGRESS_SEARCH_MAX_STREAM_PCT = 99; // why: streamed percentages are clamped below completion so the bar cannot finish before the result lands.
export const PROGRESS_SEARCH_STEP_PCT = 1; // why: each streamed search update may advance the ceiling by one point, so the bar tracks progress without over-promising.
export const PROGRESS_PLATEAU_PREPARE_FLOOR_PCT = 4; // why: the group traffic light starts at 4% so grouping a checked set is visibly acknowledged.
export const PROGRESS_PLATEAU_PREPARE_CEIL_PCT = 38; // why: preparing a group's windows is capped at ~40% of the traffic-light bar; the per-field scoring is the rest.
export const PROGRESS_PLATEAU_PREPARE_TAU_MS = 1500; // why: group preparation costs seconds; the eased bar must keep moving across that span.
export const PROGRESS_PLATEAU_STAGE_CEIL_PCT = 45; // why: the preparation stage is stamped at 45% once it completes, before scoring begins.
export const PROGRESS_PLATEAU_SCORE_CEIL_PCT = 98; // why: scoring tops out at 98%; the final two points are left for painting the lamps.
export const PROGRESS_PLATEAU_STAGE_TAU_MS = 1200; // why: scoring a group takes a second or two per field, so the bar eases over ~1.2 s to look responsive.
export const PROGRESS_WINDOWS_FLOOR_PCT = 4; // why: window readings start at 4% so the batch request is acknowledged immediately.
export const PROGRESS_WINDOWS_CEIL_PCT = 12; // why: the window-readings bar is a short pre-read; its ceiling stays low so it cannot look like the main run.
export const PROGRESS_WINDOWS_TAU_MS = 600; // why: a batch of window readings returns in well under a second, so the bar eases quickly instead of lingering at its low ceiling.

// ---------------------------------------------------------------------------
// Picker layout (columns, split handle, keyboard steps)
// ---------------------------------------------------------------------------
export const LAYOUT_STORAGE_KEY =
  'moex-proof-layout-v1'; // why: versioned browser-storage key for the user's column widths and row split; the suffix lets a future layout change start from defaults instead of migrating.
export const SELECTION_COLUMN_MIN_PX = 220; // why: below 220 px the instrument tree truncates contract names, which are how users recognise a window.
export const SELECTION_COLUMN_MAX_PX = 560; // why: above 560 px the selection column leaves too little width for charts on a laptop screen.
export const SELECTION_COLUMN_INITIAL_PX = 296; // why: default width fits "ASSET CONTRACT — CONTRACT" plus its period without wrapping.
export const NORM_COLUMN_MIN_PX = 190; // why: the normalisation list needs ~190 px to show its label plus the mode description.
export const NORM_COLUMN_MAX_PX = 480; // why: 480 px is enough for the longest normalisation hint; wider only steals chart width.
export const NORM_COLUMN_INITIAL_PX = 262; // why: default width shows the normalisation name and its short reason on one line.
export const LAYOUT_OTHER_COLUMNS_RESERVE_PX = 336; // why: width reserved for the fixed layout column and the split handle when capping a resized column.
export const LAYOUT_NARROW_VIEWPORT_PX = 940; // why: below ~940 px the two side columns are stacked, so column width is not capped by their sum.
export const SELECTION_SPLIT_MIN_PCT = 15; // why: never give the selected-windows panel less than 15% — it must stay reachable to re-open a window.
export const SELECTION_SPLIT_MAX_PCT = 85; // why: never give it more than 85% — the asset tree above must stay usable.
export const SELECTION_SPLIT_INITIAL_PCT = 50; // why: an even split is the neutral default; most users adjust it only after seeing the catalog size.
export const MIN_PICK_PANEL_HEIGHT_PX = 96; // why: a picker panel shorter than ~100 px cannot show a header plus one selectable row.
export const SPLIT_HANDLE_FALLBACK_PX = 10; // why: if the split handle has not been laid out yet, assume a 10 px grip when reserving space.
export const COLUMN_RESIZE_STEP_PX = 1; // why: an arrow key nudges a column by one pixel, matching the pointer's fine grain.
export const COLUMN_RESIZE_COARSE_STEP_PX = 40; // why: shift+arrow jumps a sensible block width so the whole layout can be re-balanced from the keyboard.
export const SPLIT_RESIZE_STEP_PCT = 2; // why: an arrow key moves the row split by 2% — a visible but reversible notch.
export const SPLIT_RESIZE_COARSE_STEP_PCT = 10; // why: shift+arrow moves the split by a tenth, so the panels can be flipped from the keyboard in a few presses.

// ---------------------------------------------------------------------------
// Ledger table & reconciliation display
// ---------------------------------------------------------------------------
export const LEDGER_BASE_COLUMNS = 10; // why: the ledger table has ten columns before the optional native spread-volume column; spans must match the row width.
export const LEDGER_RECONCILIATION_TOLERANCE_RUB = 0.5; // why: net versus cumulative is accepted as reconciled within half a ruble — the rounding noise of summed per-trade kopeck amounts.
export const LEDGER_INITIAL_ROWS = 600; // why: a daily window of about two years renders whole, while a 10k-bar H1 ledger paints its first slice without freezing the main thread.
export const LEDGER_RENDER_CHUNK_ROWS = 1000; // why: rows appended per animation frame after «Показать все» — large enough to finish 10k rows in about ten frames, small enough to keep each frame responsive.
export const LEDGER_TOTALS_PREFIX_COLUMNS = 5; // why: the totals row carries the same five label/subtotal cells before the funding, cost and net figures.
export const FX_POINT_VALUE_DRIFT_ALERT_RUB = 0.005; // why: a half-kopeck drift in the FX point value is flagged — below it the difference cannot move a position's mark.

// ---------------------------------------------------------------------------
// Panel content truncation (dev/diagnostics panes)
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// Input, persistence & axis rounding
// ---------------------------------------------------------------------------
export const PARAM_INPUT_DECIMALS = 1; // why: strategy parameters are edited to a tenth of a step-free unit; finer input cannot be represented on the search grid.
export const AXIS_DECIMALS_INTEGRAL = 0; // why: an axis whose ticks are whole numbers (contract counts, whole rubles) shows no decimals.
export const AXIS_DECIMALS_FRACTIONAL = 1; // why: an axis with fractional ticks shows one decimal — enough to separate adjacent steps, short enough for the narrow pane label.
export const SPLIT_PERSIST_PRECISION = 10; // why: the remembered row split is stored to a tenth of a percent; finer would store noise from pointer jitter.
export const FX_SWAP_SUPPORTED_FROM = '2022-12-05'; // why: FX perpetual funding is supported only from the first confirmed historical swap-point date (server history_support policy); every UI message cites this one date.
export const ISO_MONTH_LEN = 7; // why: an ISO date's month token is seven characters ("2026-03"); used to label a window by its month.
export const PROGRESS_SEARCH_START_PCT = 2; // why: the tuning button's first percentage matches the search bar's floor, so button and bar agree from the first frame.

export const WINDOW_RATE_SIGNIFICANT_DIGITS = 3; // why: compact window rates use the user-requested three significant digits.
export const CALENDAR_MONTHS_PER_YEAR = 12; // why: calendar duration converts year differences into months, independent of trading-session counts.

export const DEFAULT_OPTUNA_TRIALS = 80; // why: matches the default per-strategy trial budget in core settings.

export const DEFAULT_OPTUNA_STARTUP_TRIALS = 10; // why: matches the standard configurable TPE warmup within total trial budget.

// ---------------------------------------------------------------------------
// Header controls
// ---------------------------------------------------------------------------
export const HEADER_TIMEFRAME_LABELS = { '1h': '1Ч', '1d': '1Д' }; // why: the header carries the bar interval as a compact segmented switch; the full name stays in the settings badge.
export const HEADER_OPTUNA_TRIAL_CHOICES = [80, 160, 240, 320]; // why: the header offers the trial budget as four steps of one search length, from the default budget to a thorough one.
export const HEADER_OPTUNA_TRIALS_LABEL = 'Испытаний'; // why: the header control names the budget it sets; a bare number would be ambiguous next to the interval switch.

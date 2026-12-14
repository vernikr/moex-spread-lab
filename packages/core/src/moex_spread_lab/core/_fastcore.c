#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#ifdef MOEX_FASTCORE_SANITIZE
#define FASTCORE_MALLOC(sz) malloc(sz)
#define FASTCORE_FREE(ptr) free(ptr)
#else
#define FASTCORE_MALLOC(sz) PyMem_Malloc(sz)
#define FASTCORE_FREE(ptr) PyMem_Free(ptr)
#endif
#define SHORTFALL_TOLERANCE 1e-7
/* O(1) sliding-z gate and recompute period (#506 Wave 6); pinned against
   constants.ROLLING_Z_O1_PRODUCT by test_fastcore_constant_parity. */
#define ROLLING_Z_O1_PRODUCT 4e6
#define ROLLING_Z_RECOMPUTE_PERIOD 1024
#define MIN_EXPANDING_Z_HISTORY 2
// Mirrors SIZING_QUANTITY_CEILING in core/constants.py; the C kernel cannot import the registry.
#define SIZING_QUANTITY_CEILING 1000000
// Mirrors MAX_OPEN_TRADES in core/constants.py; the bound on concurrently open trades per window.
#define MOEX_MAX_OPEN_TRADES 64
static PyObject *k_date = NULL; static PyObject *k_cumulative_net_rub = NULL;
static PyObject *k_account_value_rub = NULL; static PyObject *k_cash_shortfall = NULL, *k_funding_rub = NULL;
static PyObject *k_funding_contracts = NULL; static PyObject *k_posted_margin_rub = NULL, *k_free_cash_rub = NULL;
static PyObject *k_peak_margin_rub = NULL;
static int ensure_interned_keys(void) { if (k_date != NULL) return 0; k_date = PyUnicode_InternFromString("date");
    k_cumulative_net_rub = PyUnicode_InternFromString("cumulative_net_rub");
    k_account_value_rub = PyUnicode_InternFromString("account_value_rub");
    k_cash_shortfall = PyUnicode_InternFromString("cash_shortfall");
    k_funding_rub = PyUnicode_InternFromString("funding_rub");
    k_funding_contracts = PyUnicode_InternFromString("funding_contracts");
    k_posted_margin_rub = PyUnicode_InternFromString("posted_margin_rub");
    k_free_cash_rub = PyUnicode_InternFromString("free_cash_rub");
    k_peak_margin_rub = PyUnicode_InternFromString("peak_margin_rub");
    if (!k_date || !k_cumulative_net_rub || !k_account_value_rub || !k_cash_shortfall ||
        !k_funding_rub || !k_funding_contracts || !k_posted_margin_rub || !k_free_cash_rub ||
        !k_peak_margin_rub) { return -1;
    }
    return 0;
}
/* Plain half-even cent rounding (#506 Wave 3): bit-for-bit with the Python
   `round2` helper (`round(x*100)/100`); NaN/Inf pass through, `-0.0` preserved
   by `rint` (result `-0.0 / 100.0 == -0.0`). No Python fallback, no errors. */
static inline double round2(double x) { if (!isfinite(x)) return x;
    double r = rint(x * 100.0); return r / 100.0;
}
/* Buffer / sequence extraction helpers */
typedef struct { Py_buffer view; void *owned; int has_view;
} BufArg; typedef enum { BUF_DOUBLE, BUF_BYTE, BUF_INT32 } BufKind;
static void buf_release_all(BufArg *buffers, size_t count) { for (size_t i = 0; i < count; i++) {
        if (buffers[i].has_view) PyBuffer_Release(&buffers[i].view); FASTCORE_FREE(buffers[i].owned);
    }
}
static int buf_set(PyObject *item, BufArg *arg, BufKind kind, Py_ssize_t i) { if (kind == BUF_DOUBLE) {
        double v = PyFloat_CheckExact(item) ? PyFloat_AS_DOUBLE(item) : PyFloat_AsDouble(item);
        if (v == -1.0 && PyErr_Occurred()) return -1; ((double *)arg->owned)[i] = v;
    } else if (kind == BUF_BYTE) { long v; if (PyBool_Check(item)) { v = item == Py_True;
        } else if (PyLong_CheckExact(item)) { v = PyLong_AsLong(item); if (v < 0 || v > 1) {
                PyErr_SetString(PyExc_TypeError, "byte flags must be 0 or 1"); return -1;
            }
        } else { PyErr_SetString(PyExc_TypeError, "byte flags must be bool or 0/1 ints"); return -1;
        }
        ((unsigned char *)arg->owned)[i] = (unsigned char)v;
    } else { long v = PyLong_AsLong(item); if (v == -1 && PyErr_Occurred()) return -1;
        if (v < INT32_MIN || v > INT32_MAX) { PyErr_SetString(PyExc_OverflowError, "int32 value out of range");
            return -1;
        }
        ((int32_t *)arg->owned)[i] = (int32_t)v;
    }
    return 0;
}
static int entry_position(double signal_z) { return (signal_z > 0.0) ? -1 : 1; }
static int mean_reversion_exit_reached(double signal_z, int position, double exit_z) {
    if (exit_z > 0.0) return fabs(signal_z) <= exit_z;
    return position > 0 ? signal_z >= -exit_z : signal_z <= exit_z;
}
static Py_ssize_t raw_quantity(double budget, double required, double uc_sum) {
    double raw = floor(budget / (required + 2.0 * uc_sum)); return (raw > 0.0) ? (Py_ssize_t)raw : 0;
}
typedef struct TradeSpec TradeSpec; static int parse_double_item(PyObject *obj, double *out);
typedef struct {
    double start_wealth, open_wealth, open_cum_net, end_wealth, end_cum_net, end_price;
    double open_topup_h, end_topup_h, twr_log;
    int any_twr_deficit, any_shortfall;
} ScalarWindow;
typedef struct {
    Py_ssize_t i, start_idx, end_idx;
    int shortfall;
    double prev_wealth, wealth, prev_free, free_cash, m_active;
    double open_wealth, topup_h, price_i, cumulative, prev_cum;
} ScalarStep;
/* Per-bar TWR step as a natural-log factor (#506 Wave 4): single log sum
   replaces the frexp mantissa/exponent accumulation; identical op order to
   `_step_twr_log` in evaluation.py — bit-for-bit C↔Python parity. */
static double step_twr_log(
    double prev_w, double curr_w, double prev_f, double m_active, int *out_def
) {
    double prev_def = (prev_f < -SHORTFALL_TOLERANCE) ? (-prev_f) : 0.0;
    double b_start = prev_w + prev_def;
    *out_def = (prev_def > 0.0) ? 1 : 0;
    if (b_start <= SHORTFALL_TOLERANCE) {
        if (fabs(curr_w - prev_w) <= SHORTFALL_TOLERANCE) {
            if (prev_w <= SHORTFALL_TOLERANCE) *out_def = 1;
            return 0.0;
        }
        double floor_init = (m_active > SHORTFALL_TOLERANCE) ? m_active : 1.0;
        prev_def = floor_init - prev_w; b_start = floor_init; *out_def = 1;
    }
    double v_end_pre = curr_w + prev_def;
    if (curr_w >= prev_w - SHORTFALL_TOLERANCE) return log(v_end_pre / b_start);
    double floor_m = (m_active > SHORTFALL_TOLERANCE) ? m_active : b_start;
    if (v_end_pre >= floor_m - SHORTFALL_TOLERANCE && v_end_pre > SHORTFALL_TOLERANCE) {
        return log(v_end_pre / b_start);
    }
    double above_top = fmin(b_start, floor_m);
    *out_def = 1;
    return log(above_top / b_start) - ((above_top - v_end_pre) / floor_m);
}
static void scalar_window_step(ScalarWindow *sw, const ScalarStep *st) {
    if (st->i >= st->start_idx && st->i <= st->end_idx && st->shortfall) sw->any_shortfall = 1;
    if (st->i == st->start_idx) {
        sw->start_wealth = st->wealth; sw->open_wealth = st->open_wealth;
        sw->open_cum_net = st->prev_cum; sw->open_topup_h = st->topup_h;
        if (st->shortfall) sw->any_twr_deficit = 1;
    }
    if (st->i > st->start_idx && st->i <= st->end_idx) {
        int step_def = 0;
        sw->twr_log += step_twr_log(st->prev_wealth, st->wealth, st->prev_free, st->m_active, &step_def);
        if (step_def || st->free_cash < -SHORTFALL_TOLERANCE) sw->any_twr_deficit = 1;
    }
    if (st->i == st->end_idx) {
        sw->end_wealth = st->wealth; sw->end_cum_net = st->cumulative;
        sw->end_price = st->price_i; sw->end_topup_h = st->topup_h;
    }
}
static int require_mr_window(Py_ssize_t row_count, Py_ssize_t lookback, Py_ssize_t delay) {
    if (row_count < 0 || lookback < 0 || lookback == 1 || delay < 0) {
        PyErr_SetString(PyExc_ValueError, "row_count/lookback/delay out of range"); return -1;
    }
    return 0;
}
static int require_nonneg_delay(Py_ssize_t delay) {
    if (delay < 0) { PyErr_SetString(PyExc_ValueError, "delay must be >= 0"); return -1; }
    return 0;
}
static int buf_kind_match(char fmt, Py_ssize_t itemsize, BufKind kind) {
    if (kind == BUF_DOUBLE) return fmt == 'd' && itemsize == 8;
    if (kind == BUF_INT32) return (fmt == 'i' || fmt == 'l') && itemsize == 4;
    return (fmt == 'B' || fmt == 'b' || fmt == '?') && itemsize == 1;
}
static int buf_view_ok(const Py_buffer *view, BufKind kind) { const char *f = view->format;
    if (f != NULL && (*f == '@' || *f == '^' || *f == '=' || *f == '<' || *f == '>' || *f == '!')) f++;
    return f != NULL && f[1] == '\0' && buf_kind_match(f[0], view->itemsize, kind);
}
static int buf_get(PyObject *obj, Py_ssize_t n, BufArg *arg, BufKind kind) {
    const size_t sizes[] = {sizeof(double), sizeof(unsigned char), sizeof(int32_t)};
    const char *names[] = {"double", "byte", "int32"}; size_t size = sizes[kind]; if (PyObject_CheckBuffer(obj)) {
        if (PyObject_GetBuffer(obj, &arg->view, PyBUF_SIMPLE | PyBUF_FORMAT) == 0) {
            if (buf_view_ok(&arg->view, kind) && arg->view.len == n * (Py_ssize_t)size) { arg->has_view = 1; return 0;
            }
            PyErr_Format(PyExc_TypeError, "wrong %s buffer format or length", names[kind]);
            PyBuffer_Release(&arg->view); return -1;
        }
        PyErr_Clear();
    }
    if (!PyList_Check(obj) || PyList_GET_SIZE(obj) != n) {
        PyErr_Format(PyExc_TypeError, "expected %s buffer or list of matching length", names[kind]); return -1;
    }
    arg->owned = FASTCORE_MALLOC((size_t)(n > 0 ? n : 1) * size); if (!arg->owned) { PyErr_NoMemory(); return -1; }
    for (Py_ssize_t i = 0; i < n; i++)
        if (buf_set(PyList_GET_ITEM(obj, i), arg, kind, i) < 0) return -1; return 0;
}
static void *buf_data(BufArg *arg) { return arg->has_view ? arg->view.buf : arg->owned;
}
/* O(1) sliding z for large n*lookback products (#506 Wave 6): sliding sums
   shifted by the segment anchor (the window's first element at the last full
   recompute, every 1024 slides) so a constant window keeps exactly std==0.
   Same schedule and op order as `_rolling_z_o1` — bit-for-bit C↔Python parity;
   drift bounded by the recompute period (measured <1e-13 z-units). */
static int rolling_z_slide_o1(
    const double *x, Py_ssize_t n, Py_ssize_t lookback, Py_ssize_t delay,
    Py_ssize_t start, PyObject *result
) {
    double lb = (double)lookback;
    double s = 0.0, acc = 0.0; double x0_seg = 0.0; Py_ssize_t seg_w0 = -1;
    for (Py_ssize_t index = start; index < n; index++) { Py_ssize_t signal_index = index - delay;
        Py_ssize_t w0 = signal_index - lookback;
        if (seg_w0 != w0) {
            if (seg_w0 < 0 || w0 % ROLLING_Z_RECOMPUTE_PERIOD == 0) {
                x0_seg = x[w0]; s = 0.0; acc = 0.0;
                for (Py_ssize_t j = w0; j < signal_index; j++) { double d = x[j] - x0_seg; s += d; acc += d * d; }
            } else {
                double dn = x[signal_index - 1] - x0_seg; double do_ = x[w0 - 1] - x0_seg;
                s += dn - do_; acc += dn * dn - do_ * do_;
            }
            seg_w0 = w0;
        }
        double mean = x0_seg + s / lb;
        double var = (acc - s * s / lb) / lb;
        double std = sqrt(var);
        PyObject *zf = (std > 0.0) ? PyFloat_FromDouble((x[signal_index] - mean) / std) : Py_NewRef(Py_None);
        if (!zf) return -1;
        PyList_SET_ITEM(result, index, zf);
    }
    return 0;
}
static int fill_expanding_population_z(
    const double *x, Py_ssize_t n, Py_ssize_t delay,
    const unsigned char *eligible, PyObject *result
) {
    for (Py_ssize_t i = 0; i < n; i++) PyList_SET_ITEM(result, i, Py_NewRef(Py_None));
    Py_ssize_t count = 0;
    double mean = 0.0, m2 = 0.0;
    for (Py_ssize_t signal_index = 0; signal_index < n; signal_index++) {
        if (eligible && !eligible[signal_index]) continue;
        if (count >= MIN_EXPANDING_Z_HISTORY) {
            double variance = m2 / (double)count;
            Py_ssize_t output_index = signal_index + delay;
            if (variance > 0.0 && output_index < n) {
                PyObject *zf = PyFloat_FromDouble((x[signal_index] - mean) / sqrt(variance));
                if (!zf) return -1;
                PyObject *previous = PyList_GET_ITEM(result, output_index);
                PyList_SET_ITEM(result, output_index, zf);
                Py_DECREF(previous);
            }
        }
        double delta = x[signal_index] - mean;
        count++;
        mean += delta / (double)count;
        double delta_after = x[signal_index] - mean;
        m2 += delta * delta_after;
    }
    return 0;
}

static int fill_fixed_population_z(
    const double *x, Py_ssize_t n, Py_ssize_t lookback,
    Py_ssize_t delay, PyObject *result
) {
    double lb = (double)lookback;
    Py_ssize_t start = lookback + delay;
    Py_ssize_t pre = start < n ? start : n;
    for (Py_ssize_t i = 0; i < pre; i++) PyList_SET_ITEM(result, i, Py_NewRef(Py_None));
    if (start < n && (double)n * lb >= ROLLING_Z_O1_PRODUCT) {
        return rolling_z_slide_o1(x, n, lookback, delay, start, result);
    }
    for (Py_ssize_t index = start; index < n; index++) {
        Py_ssize_t signal_index = index - delay;
        Py_ssize_t w0 = signal_index - lookback;
        double x0 = x[w0];
        double s = 0.0;
        for (Py_ssize_t j = w0; j < signal_index; j++) s += x[j] - x0;
        double md = s / lb; double mean = x0 + md;
        double acc = 0.0;
        for (Py_ssize_t j = w0; j < signal_index; j++) {
            double t = (x[j] - x0) - md; acc += t * t;
        }
        double std = sqrt(acc / lb);
        PyObject *zf = (std > 0.0)
            ? PyFloat_FromDouble((x[signal_index] - mean) / std)
            : Py_NewRef(Py_None);
        if (!zf) return -1;
        PyList_SET_ITEM(result, index, zf);
    }
    return 0;
}

/* 1. Population rolling / expanding z-score; fixed windows retain the shifted two-pass kernel. */
static PyObject *fast_compute_rolling_z(PyObject *Py_UNUSED(self), PyObject *args) {
    PyObject *spread_obj, *elig_obj = Py_None;
    Py_ssize_t lookback, delay;
    if (!PyArg_ParseTuple(args, "Onn|O", &spread_obj, &lookback, &delay, &elig_obj)) return NULL;
    if (lookback < 0 || lookback == 1 || delay < 0) {
        PyErr_SetString(PyExc_ValueError, "invalid lookback or delay"); return NULL;
    }
    if (lookback > 0 && elig_obj != Py_None) {
        PyErr_SetString(PyExc_ValueError, "eligibility masks are supported only for expanding windows");
        return NULL;
    }
    Py_ssize_t n = PyObject_Size(spread_obj); if (n < 0) return NULL;
    PyObject *result = PyList_New(n);
    if (!result) return NULL;
    if (n == 0) return result;
    BufArg buffers[2] = {0};
    if (buf_get(spread_obj, n, &buffers[0], BUF_DOUBLE) < 0) {
        buf_release_all(buffers, 2); Py_DECREF(result); return NULL;
    }
    const unsigned char *eligible = NULL;
    if (lookback == 0 && elig_obj != Py_None) {
        if (buf_get(elig_obj, n, &buffers[1], BUF_BYTE) < 0) {
            buf_release_all(buffers, 2); Py_DECREF(result); return NULL;
        }
        eligible = (const unsigned char *)buf_data(&buffers[1]);
    }
    const double *x = buf_data(&buffers[0]);
    int status = lookback == 0
        ? fill_expanding_population_z(x, n, delay, eligible, result)
        : fill_fixed_population_z(x, n, lookback, delay, result);
    buf_release_all(buffers, 2);
    if (status < 0) { Py_DECREF(result); return NULL; }
    return result;
}
static void fill_expanding_sample_z(
    const double *spreads, const unsigned char *eligible,
    Py_ssize_t n, double *z_out
) {
    Py_ssize_t count = 0;
    double mean = 0.0, m2 = 0.0;
    for (Py_ssize_t index = 0; index < n; index++) {
        if (!eligible[index]) {
            count = 0; mean = 0.0; m2 = 0.0;
            continue;
        }
        if (count >= MIN_EXPANDING_Z_HISTORY) {
            double variance = m2 / (double)(count - 1);
            if (variance > 0.0) z_out[index] = (spreads[index] - mean) / sqrt(variance);
        }
        double delta = spreads[index] - mean;
        count++;
        mean += delta / (double)count;
        double delta_after = spreads[index] - mean;
        m2 += delta * delta_after;
    }
}

/* 2. Sample rolling z-score — plain shifted two-pass (Wave 1, #524), identical op order to the Python mirror `_compute_sample_z_py` (bit-for-bit); returns array('d'). */
// NOLINTNEXTLINE(readability-function-cognitive-complexity,readability-function-size)
static PyObject *fast_calendar_sample_z(PyObject *Py_UNUSED(self), PyObject *args) {
    PyObject *spread_obj, *elig_obj, *elig_pref_obj; Py_ssize_t window; int include_current;
    if (!PyArg_ParseTuple(args, "OOOnp", &spread_obj, &elig_obj, &elig_pref_obj, &window, &include_current)) {
        return NULL;
    }
    if (window < 0 || window == 1) {
        PyErr_SetString(PyExc_ValueError, "sample z-score window must be 0 or >= 2"); return NULL;
    }
    Py_ssize_t n = PyObject_Size(spread_obj); if (n < 0) return NULL;
    /* Allocate array.array('d', [nan]*n) via the array module */
    static PyObject *array_cls = NULL; if (array_cls == NULL) { PyObject *arr_mod = PyImport_ImportModule("array");
        if (!arr_mod) return NULL; array_cls = PyObject_GetAttrString(arr_mod, "array"); Py_DECREF(arr_mod);
        if (!array_cls) return NULL;
    }
    PyObject *empty_bytes = PyBytes_FromStringAndSize(NULL, n * (Py_ssize_t)sizeof(double));
    if (!empty_bytes) return NULL; char *z_raw = PyBytes_AS_STRING(empty_bytes); for (Py_ssize_t i = 0; i < n; i++) {
        memcpy(z_raw + (size_t)i * sizeof(double), &(const double){NAN}, sizeof(double));
    }
    PyObject *out_arr = PyObject_CallFunction(array_cls, "sO", "d", empty_bytes); Py_DECREF(empty_bytes);
    if (!out_arr) return NULL; if (n == 0) return out_arr;
    Py_buffer out_view; if (PyObject_GetBuffer(out_arr, &out_view, PyBUF_WRITABLE) < 0) { Py_DECREF(out_arr);
        return NULL;
    }
    double *z_out = (double *)out_view.buf;
    BufArg buffers[3] = {0}; const double *spreads = NULL; const unsigned char *elig = NULL;
    const int32_t *elig_pref = NULL; if (buf_get(spread_obj, n, &buffers[0], BUF_DOUBLE) < 0 ||
        buf_get(elig_obj, n, &buffers[1], BUF_BYTE) < 0 ||
        buf_get(elig_pref_obj, n + 1, &buffers[2], BUF_INT32) < 0) { buf_release_all(buffers, 3);
        PyBuffer_Release(&out_view); Py_DECREF(out_arr); return NULL;
    }
    spreads = buf_data(&buffers[0]); elig = buf_data(&buffers[1]); elig_pref = buf_data(&buffers[2]);
    if (window == 0) {
        fill_expanding_sample_z(spreads, elig, n, z_out);
        buf_release_all(buffers, 3); PyBuffer_Release(&out_view); return out_arr;
    }
    Py_ssize_t inc = include_current ? 1 : 0; Py_ssize_t first_idx = window - inc; if (first_idx < 0) first_idx = 0;
    double win_d = (double)window; double win_m1 = (double)(window - 1);
    /* Shifted two-pass: shift by the first window element so a constant window
       gives exactly std==0 (matches `statistics`); same op order as the Python
       mirror — bit-for-bit C↔Python parity at plain double precision. */
    for (Py_ssize_t index = first_idx; index < n; index++) {
        Py_ssize_t start = include_current ? (index - window + 1) : (index - window);
        Py_ssize_t end = include_current ? (index + 1) : index;
        if (!elig[index] || (Py_ssize_t)(elig_pref[end] - elig_pref[start]) != window) { continue;
        }
        double x0 = spreads[start];
        double s = 0.0; for (Py_ssize_t j = start; j < end; j++) { s += spreads[j] - x0; }
        double md = s / win_d; double mean = x0 + md;
        double acc = 0.0; for (Py_ssize_t j = start; j < end; j++) { double t = (spreads[j] - x0) - md; acc += t * t;
        }
        double std = sqrt(acc / win_m1);
        z_out[index] = (std > 0.0) ? ((spreads[index] - mean) / std) : NAN;
    }
    buf_release_all(buffers, 3); PyBuffer_Release(&out_view); return out_arr;
}
static int append_trade(PyObject *trades, PyObject *tuple) { if (!tuple) return -1;
    int result = PyList_Append(trades, tuple); Py_DECREF(tuple); return result;
}
/* 3. Calendar z-score & convergence scans — zscore reasons: 0=z_reverted 1=max_hold 2=near_expiry_buffer 3=end_of_window; convergence: 2=near_expiry_buffer 3=end_of_window. */
typedef struct {
    Py_ssize_t entry_idx, signal_idx; int position; double entry_ts;
} CalendarIntent;
typedef struct {
    const double *z, *ts_days; const int32_t *dte;
    const unsigned char *sig_el, *ent_el, *ext_el;
    Py_ssize_t n, delay; double entry_z, exit_z, max_hold_days; long close_before; int close_at_end;
} CalendarZScan;
typedef struct {
    const double *dev; const int32_t *dte; const unsigned char *sig_el, *ent_el, *ext_el;
    Py_ssize_t n, delay; double threshold; long exit_days; int close_at_end;
} CalendarConvergenceScan;
static int append_calendar_intent(
    PyObject *trades, const CalendarIntent *intent, Py_ssize_t exit_idx, int reason,
    const double *signal_values
) {
    return append_trade(trades, Py_BuildValue(
        "(nniind)", intent->entry_idx, exit_idx, intent->position, reason,
        intent->signal_idx, signal_values[intent->signal_idx]
    ));
}
static int close_zscore_intents(
    const CalendarZScan *scan, CalendarIntent *open, Py_ssize_t *open_n,
    Py_ssize_t index, PyObject *trades
) {
    double exit_sig = (index >= scan->delay) ? scan->z[index - scan->delay] : NAN;
    Py_ssize_t kept = 0;
    for (Py_ssize_t k = 0; k < *open_n; k++) {
        CalendarIntent intent = open[k]; int reason = -1;
        if (!isnan(exit_sig) && mean_reversion_exit_reached(
                exit_sig, intent.position, scan->exit_z)) reason = 0;
        else if (scan->ts_days[index] - intent.entry_ts >= scan->max_hold_days) reason = 1;
        else if (scan->dte[index] <= scan->close_before) reason = 2;
        if (reason < 0) open[kept++] = intent;
        else if (append_calendar_intent(trades, &intent, index, reason, scan->z) < 0) return -1;
    }
    *open_n = kept; return 0;
}
static int scan_zscore_rows(const CalendarZScan *scan, PyObject *trades) {
    CalendarIntent *open = (CalendarIntent *)FASTCORE_MALLOC((size_t)scan->n * sizeof(CalendarIntent));
    if (!open) { PyErr_NoMemory(); return -1; }
    Py_ssize_t open_n = 0;
    for (Py_ssize_t index = 0; index < scan->n; index++) {
        if (open_n && scan->ext_el[index] && close_zscore_intents(scan, open, &open_n, index, trades) < 0) goto fail;
        Py_ssize_t sig = index - scan->delay;
        if (sig >= 0 && scan->sig_el[sig] && scan->ent_el[index]) {
            double zs = scan->z[sig];
            if (!isnan(zs) && scan->dte[index] > scan->close_before && fabs(zs) >= scan->entry_z) {
                open[open_n++] = (CalendarIntent){index, sig, entry_position(zs), scan->ts_days[index]};
            }
        }
    }
    if (scan->close_at_end) {
        for (Py_ssize_t k = 0; k < open_n; k++)
            if (append_calendar_intent(trades, &open[k], scan->n - 1, 3, scan->z) < 0) goto fail;
    }
    FASTCORE_FREE(open); return 0;
fail: FASTCORE_FREE(open); return -1;
}
static int close_convergence_intents(
    const CalendarConvergenceScan *scan, CalendarIntent *open, Py_ssize_t *open_n,
    Py_ssize_t index, PyObject *trades
) {
    if (!*open_n || !scan->ext_el[index] || scan->dte[index] > scan->exit_days) return 0;
    for (Py_ssize_t k = 0; k < *open_n; k++)
        if (append_calendar_intent(trades, &open[k], index, 2, scan->dev) < 0) return -1;
    *open_n = 0; return 0;
}
static void open_convergence_intent(
    const CalendarConvergenceScan *scan, CalendarIntent *open, Py_ssize_t *open_n,
    Py_ssize_t index
) {
    Py_ssize_t sig = index - scan->delay;
    if (sig < 0 || !scan->sig_el[sig] || !scan->ent_el[index] ||
        scan->dte[index] <= scan->exit_days) return;
    double dv = scan->dev[sig];
    if (!isnan(dv) && fabs(dv) >= scan->threshold)
        open[(*open_n)++] = (CalendarIntent){index, sig, entry_position(dv), 0.0};
}
static int scan_convergence_rows(const CalendarConvergenceScan *scan, PyObject *trades) {
    CalendarIntent *open = (CalendarIntent *)FASTCORE_MALLOC((size_t)scan->n * sizeof(CalendarIntent));
    if (!open) { PyErr_NoMemory(); return -1; }
    Py_ssize_t open_n = 0;
    for (Py_ssize_t index = 0; index < scan->n; index++) {
        if (close_convergence_intents(scan, open, &open_n, index, trades) < 0) goto fail;
        open_convergence_intent(scan, open, &open_n, index);
    }
    if (scan->close_at_end) {
        for (Py_ssize_t k = 0; k < open_n; k++)
            if (append_calendar_intent(trades, &open[k], scan->n - 1, 3, scan->dev) < 0) goto fail;
    }
    FASTCORE_FREE(open); return 0;
fail: FASTCORE_FREE(open); return -1;
}
static PyObject *fast_calendar_zscore_scan(PyObject *Py_UNUSED(self), PyObject *args) {
    PyObject *z_obj, *ts_obj, *dte_obj, *sig_el_obj, *ent_el_obj, *ext_el_obj; Py_ssize_t delay;
    double entry_z, exit_z, max_hold_days; long close_before; int close_at_end;
    if (!PyArg_ParseTuple(args, "OOOOOOndddlp", &z_obj, &ts_obj, &dte_obj, &sig_el_obj,
            &ent_el_obj, &ext_el_obj, &delay, &entry_z, &exit_z, &max_hold_days,
            &close_before, &close_at_end)) return NULL;
    if (require_nonneg_delay(delay) < 0) return NULL;
    Py_ssize_t n = PyObject_Size(z_obj); if (n < 0) return NULL;
    PyObject *trades = PyList_New(0); if (!trades || n == 0) return trades;
    BufArg buffers[6] = {0}; CalendarZScan scan = {.n = n, .delay = delay, .entry_z = entry_z,
        .exit_z = exit_z, .max_hold_days = max_hold_days, .close_before = close_before,
        .close_at_end = close_at_end};
    if (buf_get(z_obj, n, &buffers[0], BUF_DOUBLE) < 0 ||
        buf_get(ts_obj, n, &buffers[1], BUF_DOUBLE) < 0 ||
        buf_get(dte_obj, n, &buffers[2], BUF_INT32) < 0 ||
        buf_get(sig_el_obj, n, &buffers[3], BUF_BYTE) < 0 ||
        buf_get(ent_el_obj, n, &buffers[4], BUF_BYTE) < 0 ||
        buf_get(ext_el_obj, n, &buffers[5], BUF_BYTE) < 0) goto fail;
    scan.z = buf_data(&buffers[0]); scan.ts_days = buf_data(&buffers[1]); scan.dte = buf_data(&buffers[2]);
    scan.sig_el = buf_data(&buffers[3]); scan.ent_el = buf_data(&buffers[4]); scan.ext_el = buf_data(&buffers[5]);
    if (scan_zscore_rows(&scan, trades) < 0) goto fail;
    buf_release_all(buffers, 6); return trades;
fail: buf_release_all(buffers, 6); Py_DECREF(trades); return NULL;
}
static PyObject *fast_calendar_convergence_scan(PyObject *Py_UNUSED(self), PyObject *args) {
    PyObject *dev_obj, *dte_obj, *sig_el_obj, *ent_el_obj, *ext_el_obj; double threshold;
    Py_ssize_t delay; long exit_days; int close_at_end;
    if (!PyArg_ParseTuple(args, "OOOOOdnlp", &dev_obj, &dte_obj, &sig_el_obj, &ent_el_obj,
            &ext_el_obj, &threshold, &delay, &exit_days, &close_at_end)) return NULL;
    if (require_nonneg_delay(delay) < 0) return NULL;
    Py_ssize_t n = PyObject_Size(dev_obj); if (n < 0) return NULL;
    PyObject *trades = PyList_New(0); if (!trades || n == 0) return trades;
    BufArg buffers[5] = {0}; CalendarConvergenceScan scan = {.n = n, .delay = delay,
        .threshold = threshold, .exit_days = exit_days, .close_at_end = close_at_end};
    if (buf_get(dev_obj, n, &buffers[0], BUF_DOUBLE) < 0 ||
        buf_get(dte_obj, n, &buffers[1], BUF_INT32) < 0 ||
        buf_get(sig_el_obj, n, &buffers[2], BUF_BYTE) < 0 ||
        buf_get(ent_el_obj, n, &buffers[3], BUF_BYTE) < 0 ||
        buf_get(ext_el_obj, n, &buffers[4], BUF_BYTE) < 0) goto fail;
    scan.dev = buf_data(&buffers[0]); scan.dte = buf_data(&buffers[1]); scan.sig_el = buf_data(&buffers[2]);
    scan.ent_el = buf_data(&buffers[3]); scan.ext_el = buf_data(&buffers[4]);
    if (scan_convergence_rows(&scan, trades) < 0) goto fail;
    buf_release_all(buffers, 5); return trades;
fail: buf_release_all(buffers, 5); Py_DECREF(trades); return NULL;
}
/* 4. Recursive clean_obj (proof.py & calendar_spreads.py) */
static PyObject *clean_recursive(PyObject *value);
static PyObject *clean_dict_items(PyObject *value) { PyObject *out = _PyDict_NewPresized(PyDict_GET_SIZE(value));
    if (!out) return NULL; PyObject *key, *item; Py_ssize_t pos = 0; while (PyDict_Next(value, &pos, &key, &item)) {
        PyObject *cleaned = clean_recursive(item); if (!cleaned) { Py_DECREF(out); return NULL;
        }
        int rc = PyDict_SetItem(out, key, cleaned); Py_DECREF(cleaned); if (rc < 0) { Py_DECREF(out); return NULL;
        }
    }
    return out;
}
static PyObject *clean_sequence_items(PyObject *value, int is_tuple) {
    Py_ssize_t n = is_tuple ? PyTuple_GET_SIZE(value) : PyList_GET_SIZE(value); PyObject *out = PyList_New(n);
    if (!out) return NULL; for (Py_ssize_t i = 0; i < n; i++) {
        PyObject *item = is_tuple ? PyTuple_GET_ITEM(value, i) : PyList_GET_ITEM(value, i);
        PyObject *cleaned = clean_recursive(item); if (!cleaned) { Py_DECREF(out); return NULL;
        }
        PyList_SET_ITEM(out, i, cleaned);
    }
    return out;
}
static PyObject *clean_recursive(PyObject *value) { if (Py_EnterRecursiveCall(" in clean_obj()")) return NULL;
    PyObject *out; if (PyDict_Check(value)) { out = clean_dict_items(value);
    } else if (PyList_Check(value)) { out = clean_sequence_items(value, 0);
    } else if (PyTuple_Check(value)) { out = clean_sequence_items(value, 1);
    } else if (PyFloat_Check(value)) {
        double v = PyFloat_CheckExact(value) ? PyFloat_AS_DOUBLE(value) : PyFloat_AsDouble(value);
        if (v == -1.0 && PyErr_Occurred()) out = NULL; else if (isfinite(v)) { Py_INCREF(value); out = value; }
        else { Py_INCREF(Py_None); out = Py_None; }
    } else { Py_INCREF(value); out = value;
    }
    Py_LeaveRecursiveCall(); return out;
}
static PyObject *fast_clean_obj(PyObject *Py_UNUSED(self), PyObject *arg) { return clean_recursive(arg);
}
/* 5. Pair mean_reversion scan */
typedef struct { Py_ssize_t entry_idx; int position; double signal_z; } MeanReversionIntent;
typedef struct {
    PyObject *z_list, *trades, *actions; Py_ssize_t row_count, start; double entry_z, exit_z;
} MeanReversionScan;
static int append_mean_reversion_intents(
    PyObject *trades, const MeanReversionIntent *open, Py_ssize_t open_n,
    Py_ssize_t exit_idx, int forced
) {
    for (Py_ssize_t k = 0; k < open_n; k++) {
        if (append_trade(trades, Py_BuildValue(
                "(nnidi)", open[k].entry_idx, exit_idx, open[k].position,
                open[k].signal_z, forced)) < 0) return -1;
    }
    return 0;
}
static int set_mean_reversion_action(
    PyObject *actions, Py_ssize_t index, int action, int net_position
) {
    if (!actions) return 0;
    PyObject *pair = Py_BuildValue("(ii)", action, net_position); if (!pair) return -1;
    PyObject *old = PyList_GET_ITEM(actions, index); PyList_SET_ITEM(actions, index, pair);
    Py_XDECREF(old); return 0;
}
static int step_mean_reversion_scan(
    const MeanReversionScan *scan, MeanReversionIntent *open, Py_ssize_t *open_n,
    int *net_position, Py_ssize_t index
) {
    int action = *open_n ? 1 : 0;
    if (index < scan->start) return action;
    PyObject *z_obj = PyList_GET_ITEM(scan->z_list, index);
    if (z_obj == Py_None) return action;
    double signal_z;
    if (parse_double_item(z_obj, &signal_z) < 0) return -1;
    Py_ssize_t kept = 0;
    int exited = 0;
    for (Py_ssize_t k = 0; k < *open_n; k++) {
        MeanReversionIntent intent = open[k];
        if (mean_reversion_exit_reached(signal_z, intent.position, scan->exit_z)) {
            if (append_mean_reversion_intents(scan->trades, &intent, 1, index, 0) < 0) return -1;
            *net_position -= intent.position;
            exited = 1;
        } else {
            open[kept++] = intent;
        }
    }
    *open_n = kept;
    if (exited) return 2;
    action = *open_n ? 1 : 0;
    double az = fabs(signal_z);
    if (index + 1 >= scan->row_count || az < scan->entry_z) return action;
    int position = -entry_position(-signal_z);
    open[(*open_n)++] = (MeanReversionIntent){index, position, signal_z};
    *net_position += position;
    return (position > 0) ? 3 : 4;
}
static int scan_mean_reversion_rows(const MeanReversionScan *scan) {
    MeanReversionIntent *open = (MeanReversionIntent *)FASTCORE_MALLOC(
        (size_t)(scan->row_count > 0 ? scan->row_count : 1) * sizeof(MeanReversionIntent)
    );
    if (!open) { PyErr_NoMemory(); return -1; }
    Py_ssize_t open_n = 0; int net_position = 0;
    for (Py_ssize_t index = 0; index < scan->row_count; index++) {
        int action = step_mean_reversion_scan(scan, open, &open_n, &net_position, index);
        if (action < 0 || set_mean_reversion_action(
                scan->actions, index, action, net_position) < 0) goto fail;
    }
    if (open_n) {
        if (append_mean_reversion_intents(
                scan->trades, open, open_n, scan->row_count - 1, 1) < 0 ||
            set_mean_reversion_action(
                scan->actions, scan->row_count - 1, 5, net_position) < 0) goto fail;
    }
    FASTCORE_FREE(open); return 0;
fail: FASTCORE_FREE(open); return -1;
}
static PyObject *fast_mean_reversion_scan(PyObject *Py_UNUSED(self), PyObject *args) {
    PyObject *z_list; Py_ssize_t row_count, lookback, delay, decision_start = -1;
    double entry_z, exit_z;
    int want_positions;
    if (!PyArg_ParseTuple(args, "O!nnnddp|n", &PyList_Type, &z_list, &row_count, &lookback,
            &delay, &entry_z, &exit_z, &want_positions, &decision_start)) return NULL;
    if (require_mr_window(row_count, lookback, delay) < 0) return NULL;
    if (decision_start < -1) {
        PyErr_SetString(PyExc_ValueError, "decision_start must be >= 0 or omitted"); return NULL;
    }
    if (PyList_GET_SIZE(z_list) != row_count) {
        PyErr_SetString(PyExc_ValueError, "z_list length mismatch"); return NULL;
    }
    /* -1 keeps the warmup rule lookback + delay; a liquid sub-period passes 0, because its
       precomputed z already encodes the warmup bars that precede the start. */
    Py_ssize_t warmup = lookback == 0 ? MIN_EXPANDING_Z_HISTORY : lookback;
    Py_ssize_t start = decision_start >= 0 ? decision_start : warmup + delay;
    PyObject *trades = PyList_New(0); if (!trades) return NULL;
    PyObject *actions = want_positions ? PyList_New(row_count) : NULL;
    if (want_positions && !actions) { Py_DECREF(trades); return NULL; }
    MeanReversionScan scan = {z_list, trades, actions, row_count, start, entry_z, exit_z};
    if (scan_mean_reversion_rows(&scan) < 0) {
        Py_DECREF(trades); Py_XDECREF(actions); return NULL;
    }
    PyObject *ret = PyTuple_Pack(2, trades, want_positions ? actions : Py_None);
    Py_DECREF(trades); Py_XDECREF(actions); return ret;
}
/* 6. Max-affordable sizing — zero-copy buffers/lists; scalar_only=1 returns the scalar summary (Rustuna path). */
typedef struct TradeSpec { Py_ssize_t orig_idx; Py_ssize_t entry_idx; Py_ssize_t exit_idx; int sign; int open_at_end;
    double entry_spread_fill; double exit_spread_fill; double entry_margin; double ec[3]; double xc[3];
    double exit_point; Py_ssize_t quantity; Py_ssize_t remaining; Py_ssize_t terminal_remaining;
    Py_ssize_t actual_exit_idx; double margin_rub; double posted_margin; double exit_reserve;
    double gross_rub; double gross_static; double pos_mark; double entry_scaled[3]; double exit_scaled[3];
    int has_exit_costs;
} TradeSpec;
static int check_trade_specs(const TradeSpec *specs, Py_ssize_t n_trades, Py_ssize_t n) {
    for (Py_ssize_t t = 0; t < n_trades; t++) { const TradeSpec *sp = &specs[t];
        if (sp->orig_idx < 0 || sp->orig_idx >= n_trades || sp->entry_idx < 0 ||
            sp->entry_idx >= n || (sp->exit_idx != -1 && (sp->exit_idx < 0 || sp->exit_idx >= n))) {
            PyErr_SetString(PyExc_ValueError, "trade spec index out of range"); return -1;
        }
        if (t && sp->entry_idx < specs[t - 1].entry_idx) {
            PyErr_SetString(PyExc_ValueError, "trade specs must be sorted by entry_idx"); return -1;
        }
    }
    return 0;
}
static int quantity_requirement(Py_ssize_t q, const double uc[3], double margin,
                                double *out) { double f0, f1, f2;
    f0 = round2(uc[0] * (double)q); f1 = round2(uc[1] * (double)q); f2 = round2(uc[2] * (double)q);
    *out = margin * (double)q + 2.0 * (f0 + f1 + f2); return 0;
}
// NOLINTNEXTLINE(readability-function-cognitive-complexity)
static int quantity_inputs_ok(double margin, const double uc[3]) {
    return isfinite(margin) && margin > 0.0 && isfinite(uc[0]) && isfinite(uc[1]) && isfinite(uc[2]) &&
        uc[0] >= 0.0 && uc[1] >= 0.0 && uc[2] >= 0.0;
}
static int calc_max_quantity(
    double budget, double margin, const double uc[3], Py_ssize_t *out_q
) { if (!isfinite(budget) || budget <= 0.0) {
        *out_q = 0; return 0;
    }
    if (!quantity_inputs_ok(margin, uc)) {
        PyErr_SetString(PyExc_ValueError, "margin must be finite and > 0, costs finite and >= 0"); return -1;
    }
    double ratio = budget / margin;
    Py_ssize_t cap = SIZING_QUANTITY_CEILING;
    if (ratio < (double)SIZING_QUANTITY_CEILING) {
        double bounded = floor(ratio) + 2.0;
        cap = bounded >= (double)SIZING_QUANTITY_CEILING ? SIZING_QUANTITY_CEILING : (Py_ssize_t)bounded;
    }
    Py_ssize_t low = 0; /* requirement is non-decreasing, so bisect the exact boundary */
    while (low < cap) { Py_ssize_t mid = low + (cap - low + 1) / 2; double req;
        if (quantity_requirement(mid, uc, margin, &req) < 0) return -1;
        if (req <= budget + 1e-9) low = mid; else cap = mid - 1;
    }
    *out_q = low; return 0;
}
static int parse_double_item(PyObject *obj, double *out) {
    double v = PyFloat_CheckExact(obj) ? PyFloat_AS_DOUBLE(obj) : PyFloat_AsDouble(obj);
    if (v == -1.0 && PyErr_Occurred()) return -1;
    *out = v; return 0;
}
typedef struct { int funding_only; double initial; } SizingRules;
typedef struct { Py_ssize_t i, last_i, exit_capacity; int is_elig, is_exit_elig, unit_funding_contracts;
    double spread_i, point_i, exit_spread_i, exit_point_i, static_point, exit_cost_i[3];
    double daily, cost, fill_wealth, peak_margin;
    TradeSpec *open[MOEX_MAX_OPEN_TRADES]; int open_n; PyObject *accepted_out;
} SizingBarStep; static int parse_one_trade_spec(PyObject *tup, TradeSpec *sp) {
    if (!PyTuple_Check(tup) || PyTuple_GET_SIZE(tup) != 15) {
        PyErr_SetString(PyExc_ValueError, "invalid trade spec tuple"); return -1;
    }
    memset(sp, 0, sizeof(TradeSpec)); sp->orig_idx = PyLong_AsSsize_t(PyTuple_GET_ITEM(tup, 0));
    sp->entry_idx = PyLong_AsSsize_t(PyTuple_GET_ITEM(tup, 1));
    sp->exit_idx = PyLong_AsSsize_t(PyTuple_GET_ITEM(tup, 2)); sp->sign = (int)PyLong_AsLong(PyTuple_GET_ITEM(tup, 3));
    if (PyErr_Occurred()) return -1; /* indices/sign conversions, incl. overflow */
    sp->open_at_end = PyObject_IsTrue(PyTuple_GET_ITEM(tup, 4)); if (PyErr_Occurred()) return -1;
    if (parse_double_item(PyTuple_GET_ITEM(tup, 5), &sp->entry_spread_fill) < 0 ||
        parse_double_item(PyTuple_GET_ITEM(tup, 6), &sp->exit_spread_fill) < 0 ||
        parse_double_item(PyTuple_GET_ITEM(tup, 7), &sp->entry_margin) < 0 ||
        parse_double_item(PyTuple_GET_ITEM(tup, 8), &sp->ec[0]) < 0 ||
        parse_double_item(PyTuple_GET_ITEM(tup, 9), &sp->ec[1]) < 0 ||
        parse_double_item(PyTuple_GET_ITEM(tup, 10), &sp->ec[2]) < 0 ||
        parse_double_item(PyTuple_GET_ITEM(tup, 11), &sp->xc[0]) < 0 ||
        parse_double_item(PyTuple_GET_ITEM(tup, 12), &sp->xc[1]) < 0 ||
        parse_double_item(PyTuple_GET_ITEM(tup, 13), &sp->xc[2]) < 0 ||
        parse_double_item(PyTuple_GET_ITEM(tup, 14), &sp->exit_point) < 0) { return -1;
    }
    return 0;
}
static int parse_trade_specs(PyObject *specs_lst, Py_ssize_t n_trades, TradeSpec **out_specs) {
    *out_specs = NULL; if (n_trades <= 0) return 0;
    TradeSpec *specs = (TradeSpec *)FASTCORE_MALLOC((size_t)n_trades * sizeof(TradeSpec)); if (!specs) {
        PyErr_NoMemory(); return -1;
    }
    for (Py_ssize_t t = 0; t < n_trades; t++) {
        if (parse_one_trade_spec(PyList_GET_ITEM(specs_lst, t), &specs[t]) < 0) { FASTCORE_FREE(specs); return -1;
        }
    }
    *out_specs = specs; return 0;
}
static int extract_row_funding(PyObject *row, double *out_unit_funding, int *out_contracts) {
    *out_unit_funding = 0.0;
    *out_contracts = 0; PyObject *uf_obj = PyDict_GetItemWithError(row, k_funding_rub);
    if (!uf_obj && PyErr_Occurred()) return -1;
    if (uf_obj && uf_obj != Py_None && parse_double_item(uf_obj, out_unit_funding) < 0) { return -1;
    }
    PyObject *uc_obj = PyDict_GetItemWithError(row, k_funding_contracts); if (!uc_obj && PyErr_Occurred()) return -1;
    if (uc_obj && uc_obj != Py_None) {
        *out_contracts = (int)PyLong_AsLong(uc_obj); if (*out_contracts == -1 && PyErr_Occurred()) return -1;
    }
    return 0;
}
static int scale_cost_triplet(const double src[3], double qd, double dst[3], double *out_fee) {
    dst[0] = round2(src[0] * qd); dst[1] = round2(src[1] * qd); dst[2] = round2(src[2] * qd);
    *out_fee = dst[0] + dst[1] + dst[2]; return 0;
}
static int accumulate_exit_costs(
    TradeSpec *tr, const double unit_costs[3], Py_ssize_t quantity, double *out_fee
) {
    double scaled[3]; double ignored = 0.0; *out_fee = 0.0;
    if (scale_cost_triplet(unit_costs, (double)quantity, scaled, &ignored) < 0) return -1;
    for (int j = 0; j < 3; j++) {
        tr->exit_scaled[j] = round2(tr->exit_scaled[j] + scaled[j]);
        *out_fee += scaled[j];
    }
    tr->has_exit_costs = 1; return 0;
}
static int append_ssize_item(PyObject *lst, Py_ssize_t val) { PyObject *obj = PyLong_FromSsize_t(val);
    if (!obj) return -1; int rc = PyList_Append(lst, obj); Py_DECREF(obj); return rc;
}
static double trade_exit_reserve(const TradeSpec *tr) {
    return tr->exit_reserve;
}
static double open_margin(const SizingBarStep *st) {
    double total = 0.0; for (int k = 0; k < st->open_n; k++) total += st->open[k]->posted_margin;
    return total;
}
static double open_reservations(const SizingBarStep *st) {
    double total = 0.0; for (int k = 0; k < st->open_n; k++) {
        total += st->open[k]->posted_margin + trade_exit_reserve(st->open[k]);
    }
    return total;
}
static void remove_open_at(SizingBarStep *st, int index) {
    for (int k = index + 1; k < st->open_n; k++) st->open[k - 1] = st->open[k];
    st->open_n--;
}
static int move_trade(
    TradeSpec *tr, double end_val, double point, double static_point, double *out_change
) {
    double qd = (double)tr->remaining; double static_change = 0.0;
    *out_change = round2(tr->sign * (end_val - tr->pos_mark) * point * qd);
    static_change = round2(tr->sign * (end_val - tr->pos_mark) * static_point * qd);
    tr->gross_rub += *out_change; tr->gross_static += static_change; tr->pos_mark = end_val; return 0;
}
static int reduce_trade(TradeSpec *tr, Py_ssize_t quantity) {
    Py_ssize_t old_remaining = tr->remaining; tr->remaining -= quantity;
    tr->posted_margin *= (double)tr->remaining / (double)old_remaining;
    double reserve_components[3];
    return scale_cost_triplet(
        tr->ec, (double)tr->remaining, reserve_components, &tr->exit_reserve
    );
}
static int reject_ineligible_planned_exits(const SizingBarStep *st) {
    for (int k = 0; k < st->open_n; k++) {
        TradeSpec *tr = st->open[k];
        if (!tr->open_at_end && st->i == tr->exit_idx) {
            PyErr_SetString(PyExc_ValueError, "exit bar is not exit-eligible"); return -1;
        }
    }
    return 0;
}
static int apply_regular_exit(SizingBarStep *st, TradeSpec *tr) {
    int planned = (st->i == tr->exit_idx);
    double end_val = st->exit_spread_i;
    double point = st->exit_point_i;
    const double *unit_costs = st->exit_cost_i;
    if (planned) {
        end_val = tr->exit_spread_fill;
        point = tr->exit_point;
        unit_costs = tr->xc;
    }
    double change = 0.0;
    if (move_trade(tr, end_val, point, st->static_point, &change) < 0) return -1;
    Py_ssize_t quantity = tr->remaining < st->exit_capacity ? tr->remaining : st->exit_capacity;
    double fee = 0.0;
    if (accumulate_exit_costs(tr, unit_costs, quantity, &fee) < 0 ||
        reduce_trade(tr, quantity) < 0) return -1;
    st->daily += change;
    st->cost += fee;
    st->exit_capacity -= quantity;
    return 0;
}
static int step_regular_exits(SizingBarStep *st) {
    if (!st->is_exit_elig) return reject_ineligible_planned_exits(st);
    if (st->exit_capacity <= 0) return 0;
    for (int k = 0; k < st->open_n && st->exit_capacity > 0; k++) {
        TradeSpec *tr = st->open[k];
        if (tr->open_at_end || st->i < tr->exit_idx) continue;
        if (apply_regular_exit(st, tr) < 0) return -1;
        if (tr->remaining == 0) {
            tr->actual_exit_idx = st->i;
            remove_open_at(st, k);
            k--;
        }
    }
    return 0;
}
static int candidate_quantity(
    const TradeSpec *cand, double available, double initial, Py_ssize_t volume_cap,
    Py_ssize_t *out_quantity
) {
    double budget = (available > SHORTFALL_TOLERANCE) ? fmin(available, initial) : 0.0;
    if (calc_max_quantity(budget, cand->entry_margin, cand->ec, out_quantity) < 0) return -1;
    if (*out_quantity > volume_cap) *out_quantity = volume_cap;
    return 0;
}
static int open_candidate(
    SizingBarStep *st, TradeSpec *cand, Py_ssize_t candidate_index, Py_ssize_t quantity,
    double *available
) {
    double qd = (double)quantity; double entry_fee = 0.0;
    cand->quantity = quantity; cand->remaining = quantity; cand->terminal_remaining = 0;
    cand->actual_exit_idx = -1; cand->gross_rub = 0.0; cand->gross_static = 0.0;
    cand->pos_mark = cand->entry_spread_fill;
    cand->margin_rub = round2(cand->entry_margin * qd);
    if (scale_cost_triplet(cand->ec, qd, cand->entry_scaled, &entry_fee) < 0 ||
        append_ssize_item(st->accepted_out, candidate_index) < 0) { return -1;
    }
    cand->posted_margin = cand->margin_rub; cand->exit_reserve = entry_fee;
    st->cost += entry_fee; st->open[st->open_n++] = cand;
    double active_margin = open_margin(st);
    if (active_margin > st->peak_margin) st->peak_margin = active_margin;
    *available -= cand->posted_margin + entry_fee + cand->exit_reserve;
    return 0;
}
static int execute_same_day_candidate(
    SizingBarStep *st, TradeSpec *cand, double *available
) {
    if (!st->is_exit_elig) {
        PyErr_SetString(PyExc_ValueError, "exit bar is not exit-eligible"); return -1;
    }
    if (st->exit_capacity <= 0) return 0;
    double old_reservations = cand->posted_margin + cand->exit_reserve;
    double chg = 0.0; double exit_fee = 0.0;
    if (move_trade(cand, cand->exit_spread_fill, st->point_i, st->static_point, &chg) < 0) return -1;
    Py_ssize_t quantity = cand->remaining < st->exit_capacity ? cand->remaining : st->exit_capacity;
    if (accumulate_exit_costs(cand, cand->xc, quantity, &exit_fee) < 0 ||
        reduce_trade(cand, quantity) < 0) return -1;
    st->daily += chg; st->cost += exit_fee; st->exit_capacity -= quantity;
    double new_reservations = cand->posted_margin + cand->exit_reserve;
    *available += old_reservations - new_reservations + chg - exit_fee;
    if (cand->remaining == 0) {
        cand->actual_exit_idx = st->i; remove_open_at(st, st->open_n - 1);
    }
    return 0;
}
static int try_open_candidates(
    SizingBarStep *st, TradeSpec *specs, Py_ssize_t start, Py_ssize_t end,
    const SizingRules *rules, const int32_t *vol_cap, double *avail
) {
    Py_ssize_t vcap = vol_cap[st->i];
    for (Py_ssize_t c = start; c < end; c++) {
        TradeSpec *cand = &specs[c]; Py_ssize_t q = 0;
        if (candidate_quantity(cand, *avail, rules->initial, vcap, &q) < 0) return -1;
        if (q <= 0 || st->open_n >= MOEX_MAX_OPEN_TRADES) continue;
        if (open_candidate(st, cand, c, q, avail) < 0) return -1;
        if (cand->exit_idx == st->i && !cand->open_at_end &&
            execute_same_day_candidate(st, cand, avail) < 0) { return -1;
        }
    }
    return 0;
}
static int step_funding(SizingBarStep *st, double unit_funding, double *out_funding) {
    *out_funding = 0.0; if (!st->unit_funding_contracts) return 0;
    for (int k = 0; k < st->open_n; k++) {
        TradeSpec *tr = st->open[k]; double payment = 0.0;
        payment = round2(unit_funding * (double)tr->sign * (double)tr->remaining);
        tr->gross_rub += payment; tr->gross_static += payment; *out_funding += payment;
    }
    *out_funding = round2(*out_funding); return 0;
}
static int step_marks_and_terminals(SizingBarStep *st, int funding_only) {
    for (int k = 0; k < st->open_n; k++) { TradeSpec *tr = st->open[k];
        int original_terminal = tr->open_at_end && st->i == tr->exit_idx;
        int liquidity_terminal = !tr->open_at_end && st->i == st->last_i && st->i >= tr->exit_idx;
        int terminal = original_terminal || liquidity_terminal;
        if (!terminal && !st->is_elig) continue;
        double end_val = original_terminal ? tr->exit_spread_fill : st->spread_i;
        double point = original_terminal ? tr->exit_point : st->point_i; double chg = 0.0;
        if (move_trade(tr, end_val, point, st->static_point, &chg) < 0) return -1;
        st->daily += chg; if (!terminal) continue;
        double fee = 0.0;
        if (original_terminal && !funding_only &&
            accumulate_exit_costs(tr, tr->xc, tr->remaining, &fee) < 0) return -1;
        st->cost += fee; tr->terminal_remaining = tr->remaining; tr->actual_exit_idx = st->i;
        remove_open_at(st, k); k--;
    }
    return 0;
}
typedef struct { double cumulative, wealth, posted, free_cash, peak_margin; int shortfall; } LedgerRowValues;
static int emit_ledger_row(
    PyObject *ledger, Py_ssize_t i, PyObject *date_obj, const LedgerRowValues *rv
) { PyObject *entry = _PyDict_NewPresized(7); if (!entry) return -1;
    Py_INCREF(date_obj);
    PyObject *keys[7] = {
        k_date, k_cumulative_net_rub, k_account_value_rub, k_cash_shortfall,
        k_posted_margin_rub, k_free_cash_rub, k_peak_margin_rub
    };
    PyObject *values[7] = {
        date_obj, PyFloat_FromDouble(rv->cumulative), PyFloat_FromDouble(rv->wealth),
        PyBool_FromLong(rv->shortfall), PyFloat_FromDouble(rv->posted),
        PyFloat_FromDouble(rv->free_cash), PyFloat_FromDouble(rv->peak_margin)
    };
    int rc = 0;
    for (int k = 0; k < 7; k++) {
        if (!values[k] || PyDict_SetItem(entry, keys[k], values[k]) < 0) { rc = -1; break; }
    }
    for (int k = 0; k < 7; k++) Py_XDECREF(values[k]);
    if (rc < 0) { Py_DECREF(entry); return -1; }
    PyList_SET_ITEM(ledger, i, entry); return 0;
}
static int read_bar_funding(
    PyObject *rows_lst, Py_ssize_t i, int has_funding, double *out_unit_funding, int *out_contracts
) {
    *out_unit_funding = 0.0; *out_contracts = 0;
    if (!has_funding) return 0;
    PyObject *row = PyList_GET_ITEM(rows_lst, i);
    if (!PyDict_Check(row)) { PyErr_SetString(PyExc_TypeError, "rows entries must be dicts"); return -1; }
    return extract_row_funding(row, out_unit_funding, out_contracts);
}
static double persist_open_positions(
    SizingBarStep *step, TradeSpec **open_list, int *open_n, double posted_unit, int revalue
) {
    *open_n = step->open_n; double posted = 0.0;
    for (int k = 0; k < *open_n; k++) {
        TradeSpec *trade = step->open[k]; open_list[k] = trade;
        if (revalue) trade->posted_margin = posted_unit * (double)trade->remaining;
        posted += trade->posted_margin;
    }
    return posted;
}
static double advance_topup_hurdle(double topup_h, double prev_free, double growth) {
    double prev_def = (prev_free < -SHORTFALL_TOLERANCE) ? (-prev_free) : 0.0;
    return (topup_h != 0.0 || prev_def != 0.0) ? (topup_h * growth + prev_def * (growth - 1.0)) : 0.0;
}
static PyObject *build_accepted_tuples(
    PyObject *accepted_out, const TradeSpec *specs, int scalar_only
) { Py_ssize_t n_acc = PyList_GET_SIZE(accepted_out); PyObject *acc_tuples = PyList_New(n_acc);
    if (!acc_tuples) return NULL; if (n_acc > 0 && specs == NULL) { Py_DECREF(acc_tuples);
        PyErr_SetString(PyExc_RuntimeError, "accepted trades present without trade specs"); return NULL;
    }
    for (Py_ssize_t a = 0; a < n_acc; a++) { Py_ssize_t sp_idx = PyLong_AsSsize_t(PyList_GET_ITEM(accepted_out, a));
        const TradeSpec *sp = &specs[sp_idx]; PyObject *tup = NULL; if (scalar_only) {
            tup = Py_BuildValue("(nnd)", sp->orig_idx, sp->quantity, sp->margin_rub);
        } else { double gross_rounded = 0.0, static_rounded = 0.0;
            gross_rounded = round2(sp->gross_rub); static_rounded = round2(sp->gross_static);
            tup = Py_BuildValue(
                "(nndddddddddinn)",
                sp->orig_idx, sp->quantity, sp->margin_rub, gross_rounded, static_rounded,
                sp->entry_scaled[0], sp->entry_scaled[1], sp->entry_scaled[2],
                sp->exit_scaled[0], sp->exit_scaled[1], sp->exit_scaled[2],
                sp->has_exit_costs, sp->terminal_remaining, sp->actual_exit_idx
            );
        }
        if (!tup) { Py_DECREF(acc_tuples); return NULL;
        }
        PyList_SET_ITEM(acc_tuples, a, tup);
    }
    return acc_tuples;
}
static PyObject *pack_sizing_output(
    PyObject *accepted_out, const TradeSpec *specs, PyObject *ledger,
    const ScalarWindow *sw, double p0, int scalar_only
) {
    PyObject *acc_tuples = build_accepted_tuples(accepted_out, specs, scalar_only);
    if (!acc_tuples) return NULL;
    PyObject *ret_obj = NULL;
    if (scalar_only) {
        PyObject *summary = Py_BuildValue(
            "(ddddddddddii)",
            p0, sw->end_price, sw->end_wealth, sw->end_cum_net, sw->start_wealth, sw->open_wealth,
            sw->open_cum_net, sw->open_topup_h, sw->end_topup_h, sw->twr_log,
            sw->any_twr_deficit, sw->any_shortfall
        );
        if (summary) { ret_obj = PyTuple_Pack(2, summary, acc_tuples); Py_DECREF(summary); }
    } else {
        ret_obj = PyTuple_Pack(2, ledger, acc_tuples);
    }
    Py_DECREF(acc_tuples); return ret_obj;
}
typedef struct {
    PyObject *dates_lst, *prices_obj, *spreads_obj, *points_obj, *posted_obj;
    PyObject *elig_obj, *entry_elig_obj, *exit_elig_obj, *vol_cap_obj;
    PyObject *exit_spreads_obj, *exit_points_obj, *exit_c0_obj, *exit_c1_obj, *exit_c2_obj;
    PyObject *rows_lst, *specs_lst;
    double initial, static_point;
    int funding_only, has_funding, scalar_only, legacy_api;
    Py_ssize_t start_idx, end_idx;
} SizingArguments;
typedef struct {
    BufArg buffers[13];
    const double *prices, *spreads, *points, *posted_units;
    const double *exit_spreads, *exit_points, *exit_c0, *exit_c1, *exit_c2;
    const unsigned char *elig, *entry_elig, *exit_elig;
    const int32_t *vol_cap;
} SizingColumns;
static int parse_sizing_arguments(PyObject *args, SizingArguments *a) {
    a->static_point = 1.0; a->scalar_only = 0; a->legacy_api = 0;
    a->start_idx = 0; a->end_idx = -1;
    if (PyTuple_GET_SIZE(args) < 20) {
        a->legacy_api = 1;
        return PyArg_ParseTuple(
            args, "O!OOOOOOOOO!O!dpp|pnn", &PyList_Type, &a->dates_lst,
            &a->prices_obj, &a->spreads_obj, &a->points_obj, &a->posted_obj,
            &a->elig_obj, &a->entry_elig_obj, &a->exit_elig_obj, &a->vol_cap_obj,
            &PyList_Type, &a->rows_lst, &PyList_Type, &a->specs_lst,
            &a->initial, &a->funding_only, &a->has_funding,
            &a->scalar_only, &a->start_idx, &a->end_idx
        );
    }
    return PyArg_ParseTuple(
        args, "O!" "OOOOOOOOOOOOO" "O!O!" "ddpp|pnn", &PyList_Type, &a->dates_lst,
        &a->prices_obj, &a->spreads_obj, &a->points_obj, &a->posted_obj,
        &a->elig_obj, &a->entry_elig_obj, &a->exit_elig_obj, &a->vol_cap_obj,
        &a->exit_spreads_obj, &a->exit_points_obj, &a->exit_c0_obj, &a->exit_c1_obj,
        &a->exit_c2_obj, &PyList_Type, &a->rows_lst, &PyList_Type, &a->specs_lst,
        &a->initial, &a->static_point, &a->funding_only, &a->has_funding,
        &a->scalar_only, &a->start_idx, &a->end_idx
    );
}
static int acquire_extended_sizing_columns(
    const SizingArguments *a, Py_ssize_t n, SizingColumns *c
) {
    if (a->legacy_api) return 0;
    if (buf_get(a->exit_spreads_obj, n, &c->buffers[8], BUF_DOUBLE) < 0 ||
        buf_get(a->exit_points_obj, n, &c->buffers[9], BUF_DOUBLE) < 0 ||
        buf_get(a->exit_c0_obj, n, &c->buffers[10], BUF_DOUBLE) < 0 ||
        buf_get(a->exit_c1_obj, n, &c->buffers[11], BUF_DOUBLE) < 0 ||
        buf_get(a->exit_c2_obj, n, &c->buffers[12], BUF_DOUBLE) < 0) return -1;
    return 0;
}
static int acquire_sizing_columns(
    const SizingArguments *a, Py_ssize_t n, SizingColumns *c
) {
    if (buf_get(a->prices_obj, n, &c->buffers[0], BUF_DOUBLE) < 0 ||
        buf_get(a->spreads_obj, n, &c->buffers[1], BUF_DOUBLE) < 0 ||
        buf_get(a->points_obj, n, &c->buffers[2], BUF_DOUBLE) < 0 ||
        buf_get(a->posted_obj, n, &c->buffers[3], BUF_DOUBLE) < 0 ||
        buf_get(a->elig_obj, n, &c->buffers[4], BUF_BYTE) < 0 ||
        buf_get(a->entry_elig_obj, n, &c->buffers[5], BUF_BYTE) < 0 ||
        buf_get(a->exit_elig_obj, n, &c->buffers[6], BUF_BYTE) < 0 ||
        buf_get(a->vol_cap_obj, n, &c->buffers[7], BUF_INT32) < 0 ||
        acquire_extended_sizing_columns(a, n, c) < 0) return -1;
    c->prices = buf_data(&c->buffers[0]); c->spreads = buf_data(&c->buffers[1]);
    c->points = buf_data(&c->buffers[2]); c->posted_units = buf_data(&c->buffers[3]);
    c->elig = buf_data(&c->buffers[4]); c->entry_elig = buf_data(&c->buffers[5]);
    c->exit_elig = buf_data(&c->buffers[6]); c->vol_cap = (const int32_t *)buf_data(&c->buffers[7]);
    c->exit_spreads = a->legacy_api ? c->spreads : buf_data(&c->buffers[8]);
    c->exit_points = a->legacy_api ? c->points : buf_data(&c->buffers[9]);
    if (!a->legacy_api) {
        c->exit_c0 = buf_data(&c->buffers[10]); c->exit_c1 = buf_data(&c->buffers[11]);
        c->exit_c2 = buf_data(&c->buffers[12]);
    }
    return 0;
}
// NOLINTNEXTLINE(readability-function-cognitive-complexity,readability-function-size)
static PyObject *fast_size_proof_metrics(PyObject *Py_UNUSED(self), PyObject *args) {
    SizingArguments parsed = {0};
    if (!parse_sizing_arguments(args, &parsed)) return NULL;
    PyObject *dates_lst = parsed.dates_lst;
    PyObject *rows_lst = parsed.rows_lst, *specs_lst = parsed.specs_lst;
    double initial = parsed.initial, static_point = parsed.static_point;
    int funding_only = parsed.funding_only, has_funding = parsed.has_funding;
    int scalar_only = parsed.scalar_only, legacy_api = parsed.legacy_api;
    Py_ssize_t start_idx = parsed.start_idx, end_idx = parsed.end_idx;
    if (ensure_interned_keys() < 0) return NULL;
    Py_ssize_t n = PyList_GET_SIZE(dates_lst); if (has_funding && PyList_GET_SIZE(rows_lst) != n) {
        PyErr_SetString(PyExc_ValueError, "rows must match dates"); return NULL;
    }
    if (end_idx < 0 || end_idx >= n) end_idx = n - 1; if (start_idx < 0) start_idx = 0;
    Py_ssize_t n_trades = PyList_GET_SIZE(specs_lst); SizingColumns columns = {0};
    const double *prices, *spreads, *points, *posted_units;
    const double *exit_spreads, *exit_points, *exit_c0, *exit_c1, *exit_c2;
    const unsigned char *elig, *entry_elig, *exit_elig; const int32_t *vol_cap;
    TradeSpec *specs = NULL; PyObject *ledger = NULL; PyObject *accepted_out = NULL; PyObject *ret_obj = NULL;
    if (acquire_sizing_columns(&parsed, n, &columns) < 0 ||
        parse_trade_specs(specs_lst, n_trades, &specs) < 0) goto cleanup;
    if (check_trade_specs(specs, n_trades, n) < 0) goto cleanup;
    prices = columns.prices; spreads = columns.spreads; points = columns.points;
    posted_units = columns.posted_units; elig = columns.elig; entry_elig = columns.entry_elig;
    exit_elig = columns.exit_elig; vol_cap = columns.vol_cap;
    exit_spreads = columns.exit_spreads; exit_points = columns.exit_points;
    exit_c0 = columns.exit_c0; exit_c1 = columns.exit_c1; exit_c2 = columns.exit_c2;
    if (!scalar_only) { ledger = PyList_New(n); if (!ledger) goto cleanup;
    }
    accepted_out = PyList_New(0); if (!accepted_out) goto cleanup;
    double cumulative = 0.0, free_cash = initial, posted = 0.0; double wealth = initial, topup_h = 0.0;
    SizingRules rules = {funding_only, initial}; double p0 = (n > 0) ? prices[0] : 1.0;
    ScalarWindow sw = {initial, initial, 0.0, initial, 0.0, p0, 0.0, 0.0, 0.0, 0, 0};
    TradeSpec *open_list[MOEX_MAX_OPEN_TRADES]; int open_n = 0; Py_ssize_t next_trade_cursor = 0;
    for (Py_ssize_t i = 0; i < n; i++) {
        double unit_funding = 0.0; int unit_funding_contracts = 0;
        if (read_bar_funding(rows_lst, i, has_funding, &unit_funding, &unit_funding_contracts) < 0) goto cleanup;
        int is_elig = elig[i]; int is_entry_elig = entry_elig[i]; int is_exit_elig = exit_elig[i];
        double prev_wealth = wealth, prev_free = free_cash, prev_posted = posted;
        double growth = (i > 0) ? (prices[i] / prices[i - 1]) : 1.0;
        SizingBarStep step = {
            .i = i, .last_i = n - 1, .exit_capacity = vol_cap[i],
            .is_elig = is_elig, .is_exit_elig = is_exit_elig,
            .unit_funding_contracts = unit_funding_contracts, .spread_i = spreads[i],
            .point_i = points[i], .exit_spread_i = exit_spreads[i],
            .exit_point_i = exit_points[i], .static_point = static_point,
            .exit_cost_i = {
                legacy_api ? 0.0 : exit_c0[i],
                legacy_api ? 0.0 : exit_c1[i],
                legacy_api ? 0.0 : exit_c2[i]
            },
            .fill_wealth = wealth, .open_n = open_n, .accepted_out = accepted_out
        };
        for (int k = 0; k < open_n; k++) step.open[k] = open_list[k];
        step.peak_margin = open_margin(&step);
        step.fill_wealth += fmax(prev_free, 0.0) * (growth - 1.0);
        if (step_regular_exits(&step) < 0) goto cleanup;
        double available = step.fill_wealth + step.daily - step.cost - open_reservations(&step);
        while (next_trade_cursor < n_trades && specs[next_trade_cursor].entry_idx < i) next_trade_cursor++;
        Py_ssize_t cstart = next_trade_cursor;
        while (next_trade_cursor < n_trades && specs[next_trade_cursor].entry_idx == i) next_trade_cursor++;
        if (is_entry_elig && cstart < next_trade_cursor) {
            if (try_open_candidates(&step, specs, cstart, next_trade_cursor, &rules, vol_cap,
                    &available) < 0) goto cleanup;
        }
        double funding = 0.0;
        if (step_funding(&step, unit_funding, &funding) < 0) goto cleanup;
        if (step_marks_and_terminals(&step, funding_only) < 0) goto cleanup;
        posted = persist_open_positions(&step, open_list, &open_n, posted_units[i], is_elig || is_entry_elig);
        double prev_cum = cumulative;
        step.daily = round2(step.daily + funding); step.cost = round2(step.cost);
        cumulative = round2(cumulative + step.daily - step.cost);
        topup_h = advance_topup_hurdle(topup_h, prev_free, growth);
        double open_w = step.fill_wealth; wealth = open_w + step.daily - step.cost;
        free_cash = wealth - posted; int shortfall = (free_cash < -SHORTFALL_TOLERANCE);
        double m_active = fmax(fmax(prev_posted, posted), step.peak_margin);
        if (scalar_only) {
            ScalarStep st = {i, start_idx, end_idx, shortfall, prev_wealth, wealth, prev_free, free_cash, m_active, open_w, topup_h, prices[i], cumulative, prev_cum};
            scalar_window_step(&sw, &st);
        } else {
            LedgerRowValues rv = {cumulative, wealth, posted, free_cash, m_active, shortfall};
            if (emit_ledger_row(ledger, i, PyList_GET_ITEM(dates_lst, i), &rv) < 0) goto cleanup;
        }
    }
    ret_obj = pack_sizing_output(accepted_out, specs, ledger, &sw, p0, scalar_only);
cleanup: Py_XDECREF(ledger); Py_XDECREF(accepted_out); buf_release_all(columns.buffers, 13); FASTCORE_FREE(specs);
    return ret_obj;
}
static PyMethodDef FastCoreMethods[] = {
    {"compute_rolling_z", fast_compute_rolling_z, METH_VARARGS, "Exact fixed or expanding population z-score."},
    {"calendar_sample_z", fast_calendar_sample_z, METH_VARARGS, "Sample fixed-window or prior-history expanding z-score."},
    {"calendar_zscore_scan", fast_calendar_zscore_scan, METH_VARARGS, "Exact calendar zscore_trades scan."},
    {"calendar_convergence_scan", fast_calendar_convergence_scan, METH_VARARGS, "Exact calendar convergence_trades scan."},
    {"clean_obj", fast_clean_obj, METH_O, "Recursively replace non-finite floats with None."},
    {"mean_reversion_scan", fast_mean_reversion_scan, METH_VARARGS, "Fast mean reversion state machine scan."},
    {"size_proof_metrics", fast_size_proof_metrics, METH_VARARGS, "Exact metrics_only max-affordable sizing scan."},
    {NULL, NULL, 0, NULL}
}; static struct PyModuleDef fastcore_module = { PyModuleDef_HEAD_INIT,
    "_fastcore",
    "Optional C99 accelerator for exact rolling z-score, calendar scans, payload cleaning, MR scan, and sizing.",
    -1,
    FastCoreMethods,
    NULL,
    NULL,
    NULL,
    NULL
}; PyMODINIT_FUNC PyInit__fastcore(void) { return PyModule_Create(&fastcore_module);
}

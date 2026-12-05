"""Print-only: explain why _compute_weekly_structure_sltp returned None."""

def explain(s, pair, direction, entry, w_low, w_high, w_atr, support, resistance):
    try:
        buy = str(direction).upper() == "BUY"
        digits = 5 if s.pip < 0.001 else 3
        buffer = max(s.MIN_SL_BUFFER_PIPS * s.pip, s.ATR_BUFFER_FRAC * w_atr)
        anchor = float(w_low if buy else w_high)
        raw = max(abs(entry - anchor) + buffer, s.FLOOR_ATR_MULT * w_atr)
        sl = round(entry - raw if buy else entry + raw, digits)
        front = s.FRONT_RUN_PIPS * s.pip
        tp = round(float(resistance) - front if buy else float(support) + front, digits)
        rr = abs(tp - entry) / abs(entry - sl) if entry != sl else 0.0
        if (sl >= entry) if buy else (sl <= entry):
            why = "SL_WRONG_SIDE"
        elif (tp <= entry) if buy else (tp >= entry):
            why = "TP_WRONG_SIDE"
        elif s.W_ENFORCE_MIN_RR and rr < s.MIN_RR:
            why = "RR_BELOW_MIN"
        else:
            why = "UNEXPLAINED"
        print(f"    [W-DIAG] {pair} {direction} why={why} entry={entry} sl={sl} tp={tp} "
              f"rr={rr:.2f} min_rr={s.MIN_RR} enforce={s.W_ENFORCE_MIN_RR} "
              f"support={support} resistance={resistance} w_low={w_low} w_high={w_high} "
              f"w_atr={w_atr:.5f}")
    except Exception as exc:
        print(f"    [W-DIAG] {pair} failed (non-fatal): {type(exc).__name__}: {exc}")

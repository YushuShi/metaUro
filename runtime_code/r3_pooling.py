"""Admit reviewed ratio estimates with usable Wald uncertainty and unknown N."""
import math


def sample_size_eligible(row):
    value = row.get("Sample Size")
    if value is not None and str(value).strip().lower() not in {"", "-", "nan", "<na>"}:
        try:
            size = float(str(value).replace(",", ""))
            return math.isfinite(size) and size > 0 and size.is_integer()
        except ValueError:
            return False
    if row.get("r3_wald_poolable") is not True or row.get("Effect Type") not in {"OR", "HR", "RR", "IRR"}:
        return False
    try:
        point, lower, upper, se = (float(row[key]) for key in ("Effect Size", "Lower CI", "Upper CI", "SE"))
    except (ValueError, TypeError, KeyError):
        return False
    return all(math.isfinite(x) for x in (point, lower, upper, se)) and 0 < lower <= point <= upper and lower < upper and se > 0


def enough_information(frame):
    import pandas as pd

    if frame.empty:
        return pd.Series(False, index=frame.index, dtype=bool)
    if "Sample Size" not in frame.columns:
        return frame.apply(sample_size_eligible, axis=1)
    size = pd.to_numeric(frame["Sample Size"].astype(str).str.replace(",", "", regex=False), errors="coerce")
    valid = size.gt(0) & size.mod(1).eq(0)
    if "r3_wald_poolable" in frame.columns:
        valid |= frame["r3_wald_poolable"].eq(True) & size.isna() & frame.apply(sample_size_eligible, axis=1)
    return valid


# The native source files are immutable. Install the reviewed change in the
# assembled copies used by the web engines, batch analysis and summaries.
ANALYSIS_GATE = '''    # The protocol requires total N, while exact cases are optional.
    if 'Sample Size' in df_clean.columns:
        sample_n = pd.to_numeric(df_clean['Sample Size'].astype(str).str.replace(',', '', regex=False), errors='coerce')
        df_clean = df_clean.loc[sample_n.gt(0) & sample_n.mod(1).eq(0)].copy()
    else:
        df_clean = df_clean.iloc[0:0].copy()
'''
SUMMARY_GATE = '''        & frame["Sample Size"].gt(0)
        & frame["Sample Size"].mod(1).eq(0)
'''


def install_assembled_policy(directory):
    replacements = {
        "meta_analysis.py": (ANALYSIS_GATE, '''    from runtime_code.r3_pooling import enough_information
    if "Sample Size" not in df_clean:
        df_clean = df_clean.assign(**{"Sample Size": None})
    df_clean = df_clean.loc[enough_information(df_clean)].copy()
'''),
        "scripts/build_summary_plots.py": (SUMMARY_GATE, '''        & enough_information(frame)
'''),
        # Keep reviewed measurement labels when the app reapplies food defaults.
        "scripts/dietary_only_policy.py": (
            "    target = exposure if exposure is not None else exposure_for(row)\n",
            "    if row.get('measurement_revision'):\n"
            "        return row\n"
            "    target = exposure if exposure is not None else exposure_for(row)\n"),
        "scripts/subexposure_policy.py": (
            "        n,e,lo,hi=(float(str(row.get(k)).replace(',','')) for k in ['Sample Size','Effect Size','Lower CI','Upper CI'])\n"
            "        if not all(math.isfinite(x) for x in [n,e,lo,hi]) or n<=0 or n!=int(n) or not lo<=e<=hi or lo>=hi:return False\n",
            "        from runtime_code.r3_pooling import sample_size_eligible\n"
            "        e,lo,hi=(float(str(row.get(k)).replace(',','')) for k in ['Effect Size','Lower CI','Upper CI'])\n"
            "        if not sample_size_eligible(row) or not all(math.isfinite(x) for x in [e,lo,hi]) or not lo<=e<=hi or lo>=hi:return False\n"),
    }
    for relative, (old, new) in replacements.items():
        path = directory / relative
        text = path.read_text()
        if text.count(old) != 1:
            raise ValueError(f"Pooling policy source changed: {relative}")
        text = text.replace(old, new)
        if relative.endswith("build_summary_plots.py"):
            anchor = "    payload = json.loads(path.read_text(encoding=\"utf-8\"))"
            text = text.replace(anchor, "    from runtime_code.r3_pooling import enough_information\n" + anchor, 1)
            text = text.replace('valid["Sample Size"].fillna(0)', 'valid["Sample Size"]')
            text = text.replace("_numeric(valid, 'Sample Size').fillna(0)", "_numeric(valid, 'Sample Size')")
            text = text.replace('"total N": int(sample_sizes.sum()),',
                                '"total N": int(sample_sizes.sum()) if sample_sizes.notna().all() else None,')
            text = text.replace('f\'{row["total N"]:,}\'',
                                'f\'{row["total N"]:,}\' if row["total N"] is not None else "—"')
            text = text.replace('f\'{row["total Cases"]:,}\', ha=',
                                'f\'{row["total Cases"]:,}\' if row["total Cases"] is not None else "—", ha=')
        replacement = path.with_suffix(".r3.py")
        replacement.write_text(text)
        replacement.replace(path)

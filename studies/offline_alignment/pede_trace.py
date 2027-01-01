"""Extract one Pede iteration trace from a MOSAIX millepede.log.

Each dict contains it, fc, fcn_value, dfcn_exp, rejects, final_chi2,
final_ndf and final_chi2_ndf. it=0 is the initial evaluation. For each it
we keep its last function evaluation (fc), including any line-search
continuations. dfcn_exp is the expected reduction, absent at it=0.

fcn_value is the printed Pede objective (five significant digits). For
the MOSAIX set fit it includes the supplied weights and error rescaling.
The full-precision chi-square and Pede's own denominator and ratio are
printed only in the final summary, so only the last dict has these values.
Do not substitute the ACTS NDF or extrapolate Pede's final NDF to earlier it.
"""
import math
import re


_HEADER = re.compile(r"(?m)^[ \t]*it[ \t]+fc[ \t]+fcn_value[ \t]+dfcn_exp\b")
_SUMMARY = re.compile(
    r"Sum\(Chi\^2\)/Sum\(Ndf\)\s*=\s*(\S+)\s+"
    r"/\s*\(\s*(\d+)\s*-\s*(\d+)\s*\)\s*=\s*(\S+)"
)
_END = re.compile(r"\d{5,7}[ \t]+F(?:MS)?[ \t]*$")


def _real(field):
    # Fortran E formats can omit E when the exponent needs three digits.
    value = field.strip().upper().replace("D", "E")
    if "E" not in value:
        value = re.sub(r"(?<=\d)([+-]\d{3})$", r"E\1", value)
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Non-finite Pede value")
    return number


def parse_trace(log_text):
    """Return one point per it or [] for a missing, ambiguous or incomplete log.

    Supports the fixed-format ploopb/ploopc rows and ordinary Sum(Chi^2)
    footer in the pinned Pede version. A log using weighted binary files
    (Sum(W*Chi^2)) needs a different denominator and is not accepted here.
    """
    headers, summaries = list(_HEADER.finditer(log_text)), list(_SUMMARY.finditer(log_text))
    if len(headers) != 1 or len(summaries) != 1:
        return []
    summary = summaries[0]
    points, last_fc = [], 0
    try:
        for row in log_text[headers[0].end():summary.start()].splitlines():
            # Skip PTLINE diagnostics and solution-only 'S' records.
            if not _END.search(row):
                continue
            # Fortran I3,I3,E12.5,...,I7,I3,I2.2,I2.2,A4. Adjacent fields
            # may touch, so splitting on whitespace loses information.
            if len(row) < 78 or not _END.fullmatch(row[69:].lstrip()):
                return []
            fc, objective, rejects = int(row[3:6]), _real(row[6:18]), int(row[62:69])
            if fc != last_fc + 1 or objective < 0 or rejects < 0:
                return []
            last_fc = fc
            if row[:3].strip():
                it = int(row[:3])
                if it != len(points):
                    return []
                points.append(dict(it=it, dfcn_exp=_real(row[19:27]) if it else None,
                                   final_chi2=None, final_ndf=None, final_chi2_ndf=None))
            elif len(points) < 2:
                return []
            points[-1].update(fc=fc, fcn_value=objective, rejects=rejects)

        chi2, ratio = _real(summary[1]), _real(summary[4])
        ndf = int(summary[2]) - int(summary[3])
        if not points or ndf <= 0 or not math.isclose(chi2 / ndf, ratio, rel_tol=1e-10):
            return []
        # A missing last line can go unnoticed when rounded objectives tie.
        loops = re.search(r"In total\s+2\s*\+\s*(\d+)\s+loops through the data files", log_text)
        if loops and last_fc != int(loops[1]):
            return []
        if not math.isclose(points[-1]["fcn_value"], chi2, rel_tol=5.1e-5):
            return []
        points[-1].update(final_chi2=chi2, final_ndf=ndf, final_chi2_ndf=ratio)
        return points
    except (ValueError, OverflowError):
        return []

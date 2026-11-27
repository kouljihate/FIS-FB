"""Soil Quality Index (SQI) used by the Analyses tab.

The index follows the standard workflow: minimum data set -> 0-1 scoring ->
weights -> weighted additive index.

1. Indicators (minimum data set)
   pH, organic matter, available N, P and K, and salinity (EC).  These are the
   values a soil analysis actually reports, so every recorded analysis can be
   scored without extra measurement.

2. Scoring, each indicator to 0..1 where 1 is optimal
   more is better          S = (x - min) / (max - min)
   less is better          S = (max - x) / (max - min)
   optimum range (pH)      S = 1 inside [low, high], then linear down to 0 at
                           the outer min / max

3. Weights
   ``weight`` per indicator, summing to 1.  Salinity and organic matter carry
   the largest share because they limit irrigated fields first.

4. Combination
   SQI = sum(S_i * W_i) / sum(W_i of the indicators that were measured)

An analysis that leaves a value empty simply drops that indicator and the
remaining weights are renormalised, so a partial analysis still scores.

The thresholds below are the K constants of the index: change them here and
every page, score and badge follows.
"""

from __future__ import annotations

#: Minimum data set of the index, with its K constants.
#: rule: 'more' (more is better), 'less' (less is better), 'optimum' (range).
SOIL_INDICATORS = (
    {
        'key': 'om', 'label': 'Organic matter', 'label_ar': 'المادة العضوية',
        'unit': '%', 'rule': 'more', 'min': 0.5, 'max': 5.0, 'weight': 0.25,
        'rule_label': 'More is better / كلما زاد كان أفضل',
    },
    {
        'key': 'ph', 'label': 'pH', 'label_ar': 'الحموضة',
        'unit': '', 'rule': 'optimum', 'low': 6.0, 'high': 7.5,
        'min': 4.5, 'max': 9.5, 'weight': 0.20,
        'rule_label': 'Optimum 6.0 – 7.5 / المدى الأمثل',
    },
    {
        'key': 'p', 'label': 'Available P', 'label_ar': 'الفوسفور',
        'unit': 'ppm', 'rule': 'more', 'min': 5.0, 'max': 40.0, 'weight': 0.15,
        'rule_label': 'More is better / كلما زاد كان أفضل',
    },
    {
        'key': 'k', 'label': 'Available K', 'label_ar': 'البوتاسيوم',
        'unit': 'ppm', 'rule': 'more', 'min': 50.0, 'max': 300.0, 'weight': 0.15,
        'rule_label': 'More is better / كلما زاد كان أفضل',
    },
    {
        'key': 'ec', 'label': 'EC (salinity)', 'label_ar': 'الملوحة',
        'unit': 'dS/m', 'rule': 'less', 'min': 0.0, 'max': 4.0, 'weight': 0.15,
        'rule_label': 'Less is better / كلما قل كان أفضل',
    },
    {
        'key': 'n', 'label': 'Available N', 'label_ar': 'الآزوت',
        'unit': 'ppm', 'rule': 'more', 'min': 5.0, 'max': 50.0, 'weight': 0.10,
        'rule_label': 'More is better / كلما زاد كان أفضل',
    },
)

#: Score classes of the index, best first.
SCORE_CLASSES = (
    (0.80, 'Very good', 'ممتاز', 'success'),
    (0.60, 'Good', 'جيد', 'primary'),
    (0.40, 'Moderate', 'متوسط', 'warning'),
    (0.20, 'Poor', 'ضعيف', 'danger'),
    (0.00, 'Very poor', 'ضعيف جدا', 'dark'),
)


def clamp(value, low=0.0, high=1.0):
    return max(low, min(high, value))


def classify(score):
    """Class of a 0..1 score, or ``None`` when there is no score."""
    if score is None:
        return None
    for threshold, label, label_ar, tone in SCORE_CLASSES:
        if score >= threshold:
            return {'score': score, 'percent': round(score * 100, 1),
                    'label': label, 'label_ar': label_ar, 'tone': tone}
    return None


def indicator_score(indicator, value):
    """One indicator to 0..1, or ``None`` when the analysis left it empty."""
    if value is None:
        return None
    rule = indicator['rule']
    if rule == 'more':
        return clamp((value - indicator['min']) / (indicator['max'] - indicator['min']))
    if rule == 'less':
        return clamp((indicator['max'] - value) / (indicator['max'] - indicator['min']))
    # optimum range: 1 inside, then linear down to 0 at the outer limits
    low, high = indicator['low'], indicator['high']
    if low <= value <= high:
        return 1.0
    if value < low:
        return clamp((value - indicator['min']) / (low - indicator['min']))
    return clamp((indicator['max'] - value) / (indicator['max'] - high))


def score_record(record):
    """Score one soil analysis: the SQI, its class and every indicator.

    Returns ``None`` when the analysis carries no scored value at all.
    """
    if not record:
        return None

    parts = []
    for indicator in SOIL_INDICATORS:
        value = record.get(indicator['key'])
        score = indicator_score(indicator, value)
        parts.append({
            'key': indicator['key'],
            'label': indicator['label'],
            'label_ar': indicator['label_ar'],
            'unit': indicator['unit'],
            'rule_label': indicator['rule_label'],
            'weight': indicator['weight'],
            'weight_percent': round(indicator['weight'] * 100, 1),
            'value': value,
            'value_text': _value_text(value, indicator['unit']),
            'score': score,
            'score_percent': round(score * 100, 1) if score is not None else None,
            'contribution': round(score * indicator['weight'], 4)
            if score is not None else None,
        })

    measured = [part for part in parts if part['score'] is not None]
    if not measured:
        return None

    total_weight = sum(part['weight'] for part in measured)
    score = sum(part['score'] * part['weight'] for part in measured) / total_weight
    weakest = min(measured, key=lambda part: part['score'])
    best = max(measured, key=lambda part: part['score'])

    result = classify(score)
    result.update({
        'parts': parts,
        'measured': len(measured),
        'total': len(parts),
        'weakest': weakest,
        'best': best,
    })
    return result


def _value_text(value, unit):
    if value is None:
        return '—'
    text = ('%.2f' % value).rstrip('0').rstrip('.')
    return ('%s %s' % (text, unit)).strip()


def average(scores):
    """Average of the scores that exist, or ``None``."""
    values = [value for value in scores if value is not None]
    if not values:
        return None
    return sum(values) / len(values)

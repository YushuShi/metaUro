"""Use the same intake view for interactive filtering and saved summaries."""

from intake_view import is_intake_estimate


INTAKE_LABEL = 'Dietary intake or supplement only'
INTAKE_EMPTY = 'Insufficient dietary intake or supplement evidence is available for this panel.'
INTAKE_COUNT = '{count} dietary intake or supplement estimates'
INTAKE_TRANSLATIONS = {
    INTAKE_LABEL: {
        'zh-CN': '仅膳食或补充剂摄入', 'zh-TW': '僅膳食或補充劑攝取',
        'nl': 'Alleen voeding of supplementen', 'ko': '식품 또는 보충제 섭취만',
    },
    INTAKE_COUNT: {
        'zh-CN': '{count} 个膳食或补充剂摄入估计值', 'zh-TW': '{count} 個膳食或補充劑攝取估計值',
        'nl': '{count} schattingen voor voeding of supplementen', 'ko': '식품 또는 보충제 섭취 추정치 {count}개',
    },
    INTAKE_EMPTY: {
        'zh-CN': '本图的膳食或补充剂摄入证据不足。', 'zh-TW': '本圖的膳食或補充劑攝取證據不足。',
        'nl': 'Onvoldoende gegevens over voeding of supplementen voor deze grafiek.',
        'ko': '이 그래프에 필요한 식품 또는 보충제 섭취 근거가 부족합니다.',
    },
    'The filter includes estimates for foods and beverages, supplements, and the total intake from both sources.': {
        'zh-CN': '此筛选条件包括食物和饮料摄入量、补充剂摄入量及两者合计的估计值。',
        'zh-TW': '此篩選條件包括食物和飲料攝取量、補充劑攝取量及兩者合計的估計值。',
        'nl': 'Het filter omvat schattingen voor voeding en dranken, supplementen en de totale inname uit beide bronnen.',
        'ko': '이 필터는 식품 및 음료 섭취량, 보충제 섭취량, 두 공급원의 총섭취량 추정치를 포함합니다.',
    },
    'Common assessment methods include food frequency questionnaires (FFQs), 24-hour dietary recalls, and diet diaries.': {
        'zh-CN': '常用的评估方法包括食物频率问卷（FFQ）、24 小时膳食回顾和饮食日记。',
        'zh-TW': '常用的評估方法包括食物頻率問卷（FFQ）、24 小時膳食回顧和飲食日記。',
        'nl': 'Veelgebruikte methoden zijn voedselfrequentievragenlijsten (FFQ), 24-uursvoedingsnavragen en voedingsdagboeken.',
        'ko': '일반적인 평가 방법에는 식품 섭취 빈도 조사(FFQ), 24시간 식이 회상법, 식사 일기가 있습니다.',
    },
    'Supplement': {
        'zh-CN': '补充剂', 'zh-TW': '補充劑', 'nl': 'Supplement', 'ko': '보충제',
    },
    'Food + supplements': {
        'zh-CN': '膳食＋补充剂', 'zh-TW': '膳食＋補充劑', 'nl': 'Voeding + supplementen', 'ko': '식품 + 보충제',
    },
    'Mixed sources': {
        'zh-CN': '混合来源', 'zh-TW': '混合來源', 'nl': 'Gemengde bronnen', 'ko': '복합 출처',
    },
}


def apply_intake_labels(soup):
    """Update the filter, separate from the individual measurements in the table."""
    option = soup.select_one('#filter-exposure-type option[value="Dietary intake only"]')
    if option:
        option['value'] = INTAKE_LABEL
        option.string = INTAKE_LABEL
    heading = soup.select_one('#dietary-heading')
    if heading:
        heading.string = INTAKE_LABEL
        for node in soup.select('.summary-counts span'):
            count, _, suffix = node.get_text(strip=True).partition(' ')
            if suffix == 'dietary-only estimates':
                node.string = INTAKE_COUNT.format(count=count)
        for node in soup.select('[aria-labelledby="dietary-heading"] .summary-plot-unavailable'):
            node.string = INTAKE_EMPTY
        for node in soup.select('[aria-labelledby="dietary-heading"] object[aria-label]'):
            node['aria-label'] = node['aria-label'].replace('Dietary ', 'Dietary intake or supplement ', 1)


def annotate_intake_rows(payload):
    # Mixed sources may combine diet and supplements or involve a biomarker.
    # Resolve this on the server without changing the study's recorded type.
    for field in ('studies', 'all_studies'):
        for row in payload.get(field) or ():
            if isinstance(row, dict) and row.get('exposure_measurement_type') == 'mixed':
                row['intake_sources_only'] = is_intake_estimate(row)


def patch_intake_filter(body):
    """Both sealed scripts use the same filter. Respect user-edited row types."""
    original = b"""if (exposureType === 'Dietary intake only') {
                if (studyExpType !== 'dietary_intake') return false;"""
    replacement = f"""if (exposureType === '{INTAKE_LABEL}') {{
                if (studyExpType !== 'dietary_intake' && studyExpType !== 'supplement' &&
                    !(studyExpType === 'mixed' && study.intake_sources_only === true)) return false;""".encode()
    mixed = b'>Mixed sources</option>'
    mixed_label = b">${study.intake_sources_only === true ? 'Food + supplements' : 'Mixed sources'}</option>"
    if body.count(original) != 1 or body.count(mixed) != 1:
        raise ValueError('Expected one measurement filter and one mixed-source option in the evidence script')
    return body.replace(original, replacement, 1).replace(mixed, mixed_label, 1)

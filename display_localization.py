"""Presentation-only terminology; canonical research data are untouched."""
import re
from functools import wraps


INTAKE_SUBTITLE = {
    'en': 'Dietary intake or supplement only',
    'zh-CN': '仅限膳食摄入或补充剂使用',
    'zh-TW': '僅限膳食攝取或補充劑使用',
    'es': 'Solo ingesta alimentaria o uso de suplementos',
    'fr': 'Apports alimentaires ou prise de compléments uniquement',
    'nl': 'Alleen voedingsinname of supplementgebruik',
    'ko': '식이 섭취 또는 보충제 사용만 포함',
}


def chinese_display(value, locale):
    if locale not in {'zh-CN', 'zh-TW'} or not isinstance(value, str):
        return value
    term = '营养因子' if locale == 'zh-CN' else '營養因子'
    # Consume existing nutrition prefixes and factor suffixes as one phrase.
    return re.sub(r'(?:营养|營養)?暴露(?:因素|因子)?', term, value)


def normalize_catalog(value):
    if isinstance(value, dict):
        return {key: chinese_display(item, key) if key in {'zh-CN', 'zh-TW'}
                else normalize_catalog(item) for key, item in value.items()}
    if isinstance(value, list):
        return [normalize_catalog(item) for item in value]
    return value


def install_plot_localization(module):
    """Overlay source renderers without editing immutable source snapshots."""
    if getattr(module, '_nutrition_display_installed', False):
        return
    for key in ('PLOT_STRINGS', 'CATEGORY_LABELS', 'GUT_EXPOSURE_LABELS', 'STYLE_STRINGS'):
        if hasattr(module, key):
            setattr(module, key, normalize_catalog(getattr(module, key)))
    if 'dietary_subtitle' in getattr(module, 'PLOT_STRINGS', {}):
        module.PLOT_STRINGS['dietary_subtitle'].update(INTAKE_SUBTITLE)
    if hasattr(module, '_site_catalog'):
        original = module._site_catalog
        @wraps(original)
        def display_catalog(*args, **kwargs):
            catalog = original(*args, **kwargs)
            normalized = normalize_catalog(catalog)
            # Summary builders add saved translation overrides to this cached
            # catalog. Preserve its identity so later lookups see those edits.
            if isinstance(catalog, dict):
                catalog.clear()
                catalog.update(normalized)
                return catalog
            return normalized
        module._site_catalog = display_catalog
    module._nutrition_display_installed = True

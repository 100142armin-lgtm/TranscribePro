"""Bidirectional term matching and parsing helpers for the glossary engine."""

import re
from typing import Any, Callable, Dict, Iterable, Iterator, List, Tuple

BILINGUAL_CSV_HEADERS = [
    "原文 (source)",
    "译文 (target)",
    "源语言 (sourceLang)",
    "目标语言 (targetLang)",
    "双向互译 (bidirectional)",
]

_SOURCE_HEADER_TOKENS = frozenset({
    "source", "src", "term", "original", "原文", "源词", "源文", "术语", "左侧",
})
_TARGET_HEADER_TOKENS = frozenset({
    "target", "tgt", "translation", "translated", "译文", "译名", "翻译", "目标词", "目标文", "右侧",
})
_HEADER_SPLIT_RE = re.compile(r"[\s()（）/\[\]|,:：]+")

_GLOSSARY_LANG_ALIASES: Dict[str, str] = {
    "中文": "zh",
    "简体中文": "zh",
    "汉语": "zh",
    "中文（简体）": "zh",
    "中文(简体)": "zh",
    "chinese": "zh",
    "chinese (simplified)": "zh",
    "英语": "en",
    "英文": "en",
    "english": "en",
    "法语": "fr",
    "法文": "fr",
    "french": "fr",
    "français": "fr",
    "马达加斯加语": "mg",
    "马拉加斯语": "mg",
    "马语": "mg",
    "malagasy": "mg",
    "斯瓦西里语": "sw",
    "斯瓦希里语": "sw",
    "swahili": "sw",
    "kiswahili": "sw",
    "西班牙语": "es",
    "西语": "es",
    "spanish": "es",
    "español": "es",
    "德语": "de",
    "德文": "de",
    "german": "de",
    "deutsch": "de",
    "日语": "ja",
    "日文": "ja",
    "japanese": "ja",
    "韩语": "ko",
    "韩文": "ko",
    "朝鲜语": "ko",
    "korean": "ko",
    "俄语": "ru",
    "俄文": "ru",
    "russian": "ru",
    "葡萄牙语": "pt",
    "葡语": "pt",
    "portuguese": "pt",
    "葡萄牙语（欧洲/非洲）": "pt-PT",
    "欧洲葡萄牙语": "pt-PT",
    "非洲葡萄牙语": "pt-PT",
    "european portuguese": "pt-PT",
    "葡萄牙语（巴西）": "pt-BR",
    "巴西葡萄牙语": "pt-BR",
    "brazilian portuguese": "pt-BR",
    "意大利语": "it",
    "意语": "it",
    "italian": "it",
    "越南语": "vi",
    "越语": "vi",
    "vietnamese": "vi",
    "泰语": "th",
    "thai": "th",
    "阿拉伯语": "ar",
    "阿语": "ar",
    "arabic": "ar",
    "印地语": "hi",
    "hindi": "hi",
    "印尼语": "id",
    "印度尼西亚语": "id",
    "indonesian": "id",
    "马来语": "ms",
    "malay": "ms",
    "土耳其语": "tr",
    "turkish": "tr",
    "荷兰语": "nl",
    "dutch": "nl",
    "波兰语": "pl", "polish": "pl",
    "瑞典语": "sv", "swedish": "sv", "丹麦语": "da", "danish": "da",
    "芬兰语": "fi", "finnish": "fi", "挪威语": "no", "norwegian": "no",
    "捷克语": "cs", "czech": "cs",
    "菲律宾语": "fil", "塔加洛语": "fil", "filipino": "fil", "tagalog": "fil",
    "乌克兰语": "uk", "ukrainian": "uk", "尼泊尔语": "ne", "nepali": "ne",
    "罗马尼亚语": "ro", "romanian": "ro", "保加利亚语": "bg", "bulgarian": "bg",
    "缅甸语": "my", "burmese": "my", "myanmar": "my",
    "匈牙利语": "hu", "马扎尔语": "hu", "匈牙利语（马扎尔语）": "hu", "hungarian": "hu",
    "希腊语": "el", "greek": "el", "塞尔维亚语": "sr", "serbian": "sr",
    "斯洛伐克语": "sk", "slovak": "sk",
    "蒙古语": "mn", "蒙语": "mn", "mongolian": "mn",
    "苗语": "hmn", "hmong": "hmn",
    "希伯来语": "he", "hebrew": "he",
    "高棉语": "km", "柬埔寨语": "km", "khmer": "km", "老挝语": "lo", "lao": "lo",
    "克罗地亚语": "hr", "croatian": "hr", "格鲁吉亚语": "ka", "georgian": "ka",
    "亚美尼亚语": "hy", "亚美尼亚": "hy", "armenian": "hy",
    "立陶宛语": "lt", "立陶宛": "lt", "lithuanian": "lt",
    "海地克里奥尔语": "ht", "克里奥尔语": "ht", "haitian creole": "ht",
    "通用": "",
    "不限": "",
    "全部": "",
    "general": "",
    "any": "",
    "all": "",
}


def is_glossary_header_row(cells: List[str]) -> bool:
    """Detect English, Chinese, or bilingual mixed header rows safely."""
    if len(cells) < 2:
        return False
    src_tokens = [tok for tok in _HEADER_SPLIT_RE.split(cells[0].strip().lower()) if tok]
    tgt_tokens = [tok for tok in _HEADER_SPLIT_RE.split(cells[1].strip().lower()) if tok]
    return (
        bool(src_tokens)
        and bool(tgt_tokens)
        and all(tok in _SOURCE_HEADER_TOKENS for tok in src_tokens)
        and all(tok in _TARGET_HEADER_TOKENS for tok in tgt_tokens)
    )


def normalize_glossary_lang(clean_value: str) -> str:
    """Normalize Chinese or English language names into canonical language codes."""
    if not clean_value:
        return ""
    return _GLOSSARY_LANG_ALIASES.get(clean_value.strip().lower(), clean_value)

_TRUTHY_DIRECTION_TOKENS = frozenset({
    "true", "1", "yes", "y", "on", "both", "bidirectional", "bi", "<->", "↔", "是", "双向", "互译",
})
_FALSY_DIRECTION_TOKENS = frozenset({
    "false", "0", "no", "n", "off", "oneway", "unidirectional", "->", "→", "否", "单向",
})


def parse_bidirectional_flag(raw_value: Any, *, default: bool = False) -> bool:
    """Parse boolean or text direction indicators into a strict bool."""
    if isinstance(raw_value, bool):
        return raw_value
    if raw_value is None:
        return default
    token = str(raw_value).strip().lower()
    if token in _TRUTHY_DIRECTION_TOKENS:
        return True
    if token in _FALSY_DIRECTION_TOKENS:
        return False
    return default


def reverse_term_view(term: Dict[str, Any]) -> Dict[str, Any]:
    """Return a swapped view of a bidirectional glossary term for reverse lookup."""
    return {
        "source": term["target"],
        "target": term["source"],
        "sourceLang": term.get("targetLang", ""),
        "targetLang": term.get("sourceLang", ""),
        "bidirectional": True,
    }


def iter_directed_terms(
    terms: Iterable[Dict[str, Any]],
    sl: str,
    tl: str,
    *,
    compatible_lang_fn: Callable[[str, str], bool],
    lang_fn: Callable[[str], str],
    fold_fn: Callable[[str], str],
) -> Iterator[Tuple[Dict[str, Any], bool]]:
    """Yield forward matches first, then synthesized reverse views for bidirectional entries."""
    req_sl = lang_fn(sl)
    req_tl = lang_fn(tl)
    term_list = list(terms)
    for term in term_list:
        if compatible_lang_fn(lang_fn(term.get("sourceLang")), req_sl) and compatible_lang_fn(
            lang_fn(term.get("targetLang")), req_tl
        ):
            yield term, False
    for term in term_list:
        if not term.get("bidirectional"):
            continue
        if fold_fn(term.get("source") or "") == fold_fn(term.get("target") or ""):
            continue
        if compatible_lang_fn(lang_fn(term.get("targetLang")), req_sl) and compatible_lang_fn(
            lang_fn(term.get("sourceLang")), req_tl
        ):
            yield reverse_term_view(term), True


def extract_text_terms(
    terms: Iterable[Dict[str, Any]],
    text: str,
    sl: str,
    tl: str,
    *,
    compatible_lang_fn: Callable[[str, str], bool],
    lang_fn: Callable[[str], str],
    fold_fn: Callable[[str], str],
    contains_term_fn: Callable[[str, str], bool],
) -> List[Dict[str, Any]]:
    """Find matching glossary terms in text, supporting reverse direction for bidirectional pairs."""
    haystack = fold_fn(text or "")
    req_sl, req_tl = lang_fn(sl), lang_fn(tl)
    if not haystack:
        return []
    matches: Dict[str, Tuple[Tuple[Any, ...], Dict[str, Any]]] = {}
    for directed, is_reverse in iter_directed_terms(
        terms, req_sl, req_tl, compatible_lang_fn=compatible_lang_fn, lang_fn=lang_fn, fold_fn=fold_fn
    ):
        source = fold_fn(directed.get("source") or "")
        if not source or not contains_term_fn(haystack, source):
            continue
        source_lang, target_lang = lang_fn(directed.get("sourceLang")), lang_fn(directed.get("targetLang"))
        # Prefer explicit language matches over generic entries, and forward entries over reversed ties.
        specificity = (
            int(bool(source_lang)) + int(source_lang == req_sl) if req_sl not in ("", "auto") else int(not source_lang),
            bool(target_lang) and target_lang == req_tl,
            bool(target_lang),
            not is_reverse,
        )
        if source not in matches or specificity > matches[source][0]:
            matches[source] = (specificity, directed)
    return [matches[source][1] for source in sorted(matches, key=len, reverse=True)]


def collect_asr_source_terms(
    terms: Iterable[Dict[str, Any]],
    source_lang: str,
    *,
    compatible_lang_fn: Callable[[str, str], bool],
    lang_fn: Callable[[str], str],
    fold_fn: Callable[[str], str],
) -> Iterator[Dict[str, Any]]:
    """Yield forward and bidirectional-reverse source terms applicable to ASR hints."""
    language = lang_fn(source_lang)
    for directed, _is_reverse in iter_directed_terms(
        terms, language, "", compatible_lang_fn=compatible_lang_fn, lang_fn=lang_fn, fold_fn=fold_fn
    ):
        if language not in ("", "auto") or not lang_fn(directed.get("sourceLang")):
            yield directed

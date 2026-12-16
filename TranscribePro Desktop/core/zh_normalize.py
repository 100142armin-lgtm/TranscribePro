"""
Chinese script normalization.

Product default for language code `zh` is **Simplified Chinese (简体中文)**.
Whisper can emit Traditional characters for `language=zh`; convert the result
after recognition so the model cannot echo a Simplified Chinese instruction.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Optional

_CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
_JAPANESE_KANA_RE = re.compile(r"[\u3041-\u3096\u309d-\u309f\u30a1-\u30fa\u30fd-\u30ff\uff66-\uff9d]")


def has_kana_in_chinese_source(text: str, language: str) -> bool:
    """Detect Japanese kana in a transcript explicitly configured as Chinese."""
    base = (language or "").lower().replace("_", "-").split("-")[0]
    return base in ("zh", "cmn", "yue") and bool(_JAPANESE_KANA_RE.search(text))

# High-frequency Traditional → Simplified fallback when zhconv is not installed.
_FALLBACK_T2S = str.maketrans({
    "們": "们", "個": "个", "這": "这", "還": "还", "來": "来", "時": "时",
    "對": "对", "會": "会", "說": "说", "過": "过", "麼": "么", "為": "为",
    "種": "种", "開": "开", "關": "关", "問": "问", "題": "题", "現": "现",
    "發": "发", "經": "经", "東": "东", "車": "车", "電": "电", "長": "长",
    "間": "间", "後": "后", "裏": "里", "裡": "里", "點": "点", "兩": "两",
    "從": "从", "國": "国", "學": "学", "業": "业", "務": "务", "與": "与",
    "無": "无", "進": "进", "運": "运", "動": "动", "總": "总", "體": "体",
    "機": "机", "構": "构", "員": "员", "號": "号", "線": "线", "網": "网",
    "語": "语", "認": "认", "識": "识", "請": "请", "謝": "谢", "嗎": "吗",
    "見": "见", "覺": "觉", "聽": "听", "讀": "读", "寫": "写", "買": "买",
    "賣": "卖", "錢": "钱", "塊": "块", "億": "亿", "萬": "万", "夠": "够",
    "應": "应", "該": "该", "當": "当", "實": "实", "際": "际", "據": "据",
    "報": "报", "處": "处", "辦": "办", "議": "议", "論": "论", "談": "谈",
    "話": "话", "詞": "词", "調": "调", "換": "换", "變": "变", "讓": "让",
    "給": "给", "帶": "带", "領": "领", "導": "导", "師": "师", "專": "专",
    "術": "术", "錶": "表", "並": "并", "於": "于", "隻": "只", "僅": "仅",
    "餘": "余", "係": "系", "統": "统", "製": "制", "畫": "画", "圖": "图",
    "書": "书", "頁": "页", "單": "单", "選": "选", "擇": "择", "確": "确",
    "裝": "装", "備": "备", "復": "复", "複": "复", "雜": "杂", "類": "类",
    "區": "区", "邊": "边", "達": "达", "遠": "远", "牠": "它", "妳": "你",
    "啟": "启", "轉": "转", "輸": "输", "測": "测", "試": "试", "驗": "验",
    "證": "证", "檔": "档", "匯": "汇", "覽": "览", "資": "资", "訊": "讯",
    "聯": "联", "繫": "系", "帳": "账", "賬": "账", "戶": "户", "額": "额",
    "費": "费", "價": "价", "銷": "销", "訂": "订", "閱": "阅", "薦": "荐",
    "優": "优", "勢": "势", "標": "标", "準": "准", "規": "规", "範": "范",
    "劃": "划", "計": "计", "貓": "猫", "鳥": "鸟", "魚": "鱼", "馬": "马",
    "鳳": "凤", "龍": "龙", "麼": "么", "後": "后", "臺": "台", "灣": "湾",
    "眾": "众", "願": "愿", "響": "响", "頭": "头", "顏": "颜", "顯": "显",
    "優": "优", "勢": "势", "華": "华", "幣": "币", "權": "权", "責": "责",
    "務": "务", "產": "产", "質": "质", "量": "量", "際": "际", "際": "际",
    "瞭": "了", "著": "着", "乾": "干", "亂": "乱", "亞": "亚", "佇": "伫",
    "佈": "布", "佔": "占", "併": "并", "來": "来", "侖": "仑", "侶": "侣",
    "俁": "俣", "俠": "侠", "倀": "伥", "倆": "俩", "倉": "仓", "個": "个",
    "們": "们", "倫": "伦", "偉": "伟", "側": "侧", "偵": "侦", "偽": "伪",
    "傑": "杰", "傖": "伧", "傘": "伞", "備": "备", "傢": "家", "傭": "佣",
    "傯": "偬", "傳": "传", "傴": "伛", "債": "债", "傷": "伤", "傾": "倾",
    "僂": "偻", "僅": "仅", "僉": "佥", "僑": "侨", "僕": "仆", "僞": "伪",
    "僥": "侥", "僨": "偾", "僱": "雇", "價": "价", "儀": "仪", "儂": "侬",
    "億": "亿", "儈": "侩", "儉": "俭", "儐": "傧", "儔": "俦", "儕": "侪",
    "儘": "尽", "償": "偿", "優": "优", "儲": "储", "儷": "俪", "儸": "㑩",
    "儺": "傩", "儻": "傥", "儼": "俨",
})


def is_chinese_lang(code: Optional[str]) -> bool:
    """True when code means Simplified Chinese / generic Chinese (product default)."""
    if not code:
        return False
    c = str(code).strip().lower().replace("_", "-")
    if c in ("zh", "zh-cn", "zh-hans", "zh-sg", "cn", "chi", "zho"):
        return True
    return c.startswith("zh-hans") or c.startswith("zh-cn")


def is_traditional_lang(code: Optional[str]) -> bool:
    if not code:
        return False
    c = str(code).strip().lower().replace("_", "-")
    if c in ("zh-tw", "zh-hk", "zh-mo", "zh-hant"):
        return True
    return c.startswith("zh-hant") or c.startswith("zh-tw") or c.startswith("zh-hk")


def has_cjk(text: str) -> bool:
    return bool(text and _CJK_RE.search(text))


_LANGUAGE_NAMES = {
    "zh": "Chinese", "en": "English", "fr": "French", "ja": "Japanese",
    "ko": "Korean", "de": "German", "es": "Spanish", "ru": "Russian",
    "pt": "Portuguese", "it": "Italian", "vi": "Vietnamese", "th": "Thai",
    "ar": "Arabic", "hi": "Hindi", "id": "Indonesian", "ms": "Malay",
    "tr": "Turkish", "nl": "Dutch", "pl": "Polish", "sv": "Swedish",
    "da": "Danish", "fi": "Finnish", "no": "Norwegian", "cs": "Czech",
    "mg": "Malagasy", "sw": "Swahili",
    "fil": "Filipino", "uk": "Ukrainian", "ne": "Nepali", "ro": "Romanian",
    "bg": "Bulgarian", "my": "Burmese", "hu": "Hungarian", "el": "Greek",
    "sr": "Serbian", "sk": "Slovak", "mn": "Mongolian", "hmn": "Hmong",
    "he": "Hebrew", "km": "Khmer", "lo": "Lao", "hr": "Croatian",
    "ka": "Georgian", "hy": "Armenian", "lt": "Lithuanian", "ht": "Haitian Creole",
}
_LANGUAGE_CODES = {name.casefold(): code for code, name in _LANGUAGE_NAMES.items()}


def recognized_language(value) -> str:
    if not isinstance(value, str):
        return "auto"
    code = value.strip().casefold().replace("_", "-")
    if is_chinese_lang(code):
        return "zh"
    if is_traditional_lang(code):
        return "zh-hant"
    primary = code.split("-", 1)[0]
    if primary == "tl":
        return "fil"
    if primary == "iw":
        return "he"
    return _LANGUAGE_CODES.get(code, primary if primary in _LANGUAGE_NAMES else "auto")


def language_display_name(code: Optional[str]) -> str:
    """Human label for MT prompts — `zh` is explicitly Simplified."""
    if not code or code == "auto":
        return "auto-detected language"
    if is_chinese_lang(code):
        return "Simplified Chinese (简体中文)"
    if is_traditional_lang(code):
        return "Traditional Chinese (繁體中文)"
    key = str(code).strip().lower().replace("_", "-")
    if key in ("pt", "pt-pt"):
        return "European Portuguese (pt-PT)"
    if key == "pt-br":
        return "Brazilian Portuguese (pt-BR)"
    return _LANGUAGE_NAMES.get(key, str(code))


def asr_script_prompt(language: Optional[str]) -> str:
    """Keep the script hint for explicit Traditional Chinese requests."""
    if is_traditional_lang(language):
        return "以下是繁體中文的句子。"
    return ""


@lru_cache(maxsize=1)
def _zhconv_mod():
    try:
        import zhconv  # type: ignore
        return zhconv
    except Exception:
        return None


def to_simplified(text: str) -> str:
    """Convert Traditional Chinese characters to Simplified when possible."""
    if not text or not has_cjk(text):
        return text
    mod = _zhconv_mod()
    if mod is not None:
        try:
            return mod.convert(text, "zh-cn")
        except Exception:
            pass
    return text.translate(_FALLBACK_T2S)


def normalize_chinese_text(text: str, lang_code: Optional[str] = "zh") -> str:
    """
    Product rule: language `zh` (and unspecified Chinese) → Simplified.
    Explicit traditional codes are left unchanged.
    """
    if not text:
        return text
    if is_traditional_lang(lang_code):
        return text
    if is_chinese_lang(lang_code) or lang_code in (None, "", "auto"):
        if has_cjk(text):
            return to_simplified(text)
    return text

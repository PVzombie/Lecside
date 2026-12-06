"""Recognize text likely copied or generated from recognition hints."""

from collections import defaultdict
from difflib import SequenceMatcher
import re


def _tokens(value):
    return re.findall(r"[^\W_]+", value.casefold())


def leading_course_title_echo_span(text, course_topic):
    """Return the removable leading span of an exact, standalone course title.

    Use the user's own title, regardless of its length or language. An exact title
    (including repeated copies) by itself is not useful classroom content. If it
    precedes other words, require a clear sentence boundary before removing it.
    Never remove a title that is part of an ordinary continuous sentence.
    """
    topic = _tokens(course_topic)
    if not topic or not text:
        return 0
    matches = list(re.finditer(r"[^\W_]+", text))
    words = [match.group().casefold() for match in matches]
    step = len(topic)
    index = span = 0
    while words[index:index + step] == topic:
        index += step
        if index == len(words):
            return len(text)
        # A period, question/exclamation mark, or line break separates a
        # standalone title from actual speech. A comma or colon is not enough.
        separator = text[matches[index - 1].end():matches[index].start()]
        if re.search(r"[.!?。！？\r\n]", separator):
            span = matches[index].start()
    return span


def _keyword_matches(words, keywords):
    """Find complete keyword phrases, taking the longest match at each position."""
    by_first_word = defaultdict(list)
    for index, phrase in enumerate(keywords):
        by_first_word[phrase[0]].append((index, phrase))
    for choices in by_first_word.values():
        choices.sort(key=lambda item: len(item[1]), reverse=True)

    matches = []
    position = 0
    while position < len(words):
        for index, phrase in by_first_word.get(words[position], ()):
            end = position + len(phrase)
            if words[position:end] == phrase:
                matches.append((index, position, end))
                position = end
                break
        else:
            position += 1
    return matches


def _keyword_echo(words, course_keywords, minimum_run):
    # Ignore empty/duplicate vocabulary entries while retaining configured order.
    terms = (tuple(_tokens(keyword)) for keyword in course_keywords)
    keywords = [list(term) for term in dict.fromkeys(term for term in terms if term)]
    if len(keywords) < minimum_run:
        return False
    matches = _keyword_matches(words, keywords)
    if len(matches) < minimum_run:
        return False

    # A long verbatim sequence remains suspicious even with real speech appended.
    consecutive = 1
    for previous, current in zip(matches, matches[1:]):
        if current[0] == previous[0] + 1 and current[1] == previous[2]:
            consecutive += 1
            if consecutive >= minimum_run:
                return True
        else:
            consecutive = 1

    # A generated explanation may join the same list using connective prose.
    ordered = SequenceMatcher(None, list(range(len(keywords))),
                              [match[0] for match in matches], autojunk=False)
    ordered_terms = [
        index for block in ordered.get_matching_blocks()
        for index in range(block.a, block.a + block.size)
    ]
    count = len(ordered_terms)
    coverage = sum(len(keywords[index]) for index in ordered_terms) / len(words)
    if count >= minimum_run and coverage >= 0.7:
        return True
    return count >= 12 and coverage >= 0.35 and count >= 0.8 * len({m[0] for m in matches})


def _prompt_echo(words, topic):
    if not topic:
        return False
    prompt = _tokens("The recording is from a classroom lecture about") + topic
    return words[:len(prompt)] == prompt


def suspected_hint_echo(text, *, course_topic="", course_keywords=()):
    """Detect a likely hint echo for a second recognition pass without hints.

    Ordinary sentences with a few relevant terms pass through. A dense stretch
    of successive configured keywords, or a substantial ordered paraphrase of
    their list, is suspicious even when mixed with other speech. This is a
    heuristic for requesting a second pass.
    """
    words = _tokens(text)
    topic = _tokens(course_topic)
    if len(topic) >= 3 and len(words) >= 3:
        ordered_similarity = SequenceMatcher(None, topic, words, autojunk=False).ratio()
        if ordered_similarity >= 0.8:
            return True
    return _prompt_echo(words, topic) or _keyword_echo(words, course_keywords, minimum_run=5)


def strong_hint_echo(text, *, course_topic="", course_keywords=()):
    """Detect substantial echoes still present after a pass without hints.

    A short, independently recognized course title or short list of terms can
    be real speech. Requiring an extensive ordered sequence avoids discarding it.
    """
    words = _tokens(text)
    return (_prompt_echo(words, _tokens(course_topic))
            or _keyword_echo(words, course_keywords, minimum_run=8))

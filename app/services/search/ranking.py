from __future__ import annotations

import re
import unicodedata
from datetime import UTC, datetime
from urllib.parse import urlparse

from app.services.search import places
from app.services.search.types import FetchedPage, QueryRelevanceProfile, SearchResult

#: Words that never say what a page is about. Function words matter most: term
#: matching is by substring, so a query term like "of" matched almost any title
#: and let off-topic results through the relevance filter. Evaluative and
#: comparison words ("best", "good", "vs") say how to choose or relate things,
#: not what about: a search engine that answers only the first word returns
#: pages that match them and nothing else.
QUERY_STOPWORDS = {
    "a",
    "about",
    "an",
    "and",
    "any",
    "are",
    "as",
    "at",
    "be",
    "best",
    "better",
    "between",
    "by",
    "can",
    "compare",
    "compared",
    "comparison",
    "could",
    "count",
    "current",
    "date",
    "did",
    "do",
    "does",
    "film",
    "find",
    "follow-up",
    "for",
    "from",
    "give",
    "good",
    "google",
    "great",
    "has",
    "have",
    "how",
    "if",
    "im",
    "in",
    "into",
    "is",
    "it",
    "its",
    "know",
    "latest",
    "look",
    "lookup",
    "many",
    "me",
    "movie",
    "much",
    "my",
    "new",
    "news",
    "nice",
    "now",
    "of",
    "on",
    "online",
    "or",
    "please",
    "recent",
    "release",
    "released",
    "releasing",
    "right",
    "search",
    "should",
    "so",
    "some",
    "tell",
    "than",
    "that",
    "the",
    "their",
    "then",
    "there",
    "these",
    "this",
    "those",
    "to",
    "today",
    "tomorrow",
    "top",
    "up",
    "updates",
    "version",
    "versus",
    "vs",
    "was",
    "web",
    "were",
    "what",
    "when",
    "where",
    "which",
    "who",
    "why",
    "will",
    "with",
    "would",
    "yesterday",
    "you",
}

#: Generic words that mark a page as reporting something recent. Only time and
#: change words: no topic, competition, product or site appears here.
FRESHNESS_TERMS = {
    "announced",
    "announces",
    "breaking",
    "current",
    "currently",
    "latest",
    "launched",
    "launches",
    "news",
    "new",
    "newest",
    "schedule",
    "upcoming",
    "recent",
    "recently",
    "release",
    "released",
    "update",
    "updated",
    "updates",
    "version",
}

#: The question words and verbs a sentence opens with, which are capitalised for
#: grammar rather than because they name something.
_SENTENCE_OPENERS = {
    "what",
    "whats",
    "who",
    "whos",
    "how",
    "when",
    "where",
    "which",
    "why",
    "is",
    "are",
    "was",
    "were",
    "do",
    "does",
    "did",
    "can",
    "could",
    "should",
    "would",
    "will",
    "tell",
    "show",
    "give",
    "find",
    "search",
    "please",
    "explain",
    "compare",
    "list",
    "i",
    "im",
    "my",
    "the",
    "a",
    "an",
    "any",
    "and",
    "or",
    "if",
    "in",
    "on",
    "for",
    "get",
    "help",
    "look",
    "suggest",
    "recommend",
    "best",
    "latest",
    "current",
    "new",
}

#: URL shapes of video and short-post pages, which rarely carry readable
#: evidence. A shape, not a list of sites.
_VIDEO_OR_POST_URL = re.compile(
    r"/(?:watch|shorts|reel|reels|status|statuses|video|videos|clip|clips)(?:/|\?|$)|[?&]v=",
    re.IGNORECASE,
)

NON_DISCRIMINATIVE_TERMS = {
    "added",
    "announced",
    "change",
    "changed",
    "changes",
    "current",
    "currently",
    "difference",
    "differences",
    "improved",
    "improvement",
    "improvements",
    "info",
    "information",
    "latest",
    "new",
    "newest",
    "news",
    "official",
    "officially",
    "recent",
    "recently",
    "release",
    "released",
    "releases",
    "releasing",
    "update",
    "updated",
    "updates",
    "upcoming",
    "version",
    "versions",
}

MIN_FETCH_RELEVANCE_SCORE = 4.0
MIN_CONTEXT_RELEVANCE_SCORE = 8.0
MIN_READABLE_TEXT_CHARS = 80


def compact(value: str) -> str:
    """Lowercase letters and digits only: one form for every spelling of a name ("Nestlé")."""

    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", value or "").lower())


def host_group(host: str) -> str:
    """Registrable-domain approximation, shared with the research pipeline.

    Imported when called: the research package imports the search types, so a
    module-level import here would be circular.
    """

    from app.services.research.textutil import host_group as research_host_group

    return research_host_group(host)


def public_suffix_class(host: str) -> str | None:
    """Public-sector or academic naming convention of a host; a weak signal."""

    from app.services.research.authority import public_suffix_class as research_suffix_class

    return research_suffix_class(host)


def build_relevance_profile(
    query: str,
    provider_query: str,
    *,
    subject_terms: list[str] | None = None,
    requires_freshness: bool | None = None,
    phrases: list[str] | None = None,
) -> QueryRelevanceProfile:
    """What a relevant result must mention, derived from the query alone.

    ``requires_freshness`` comes from the search plan when there is one (a time
    window or a news request); without a plan only generic time words in the
    query decide it. ``entity_terms`` are the names the user wrote with a capital
    letter or with digits or symbols in them, used to recognise a source that
    belongs to the subject itself.
    """

    normalized_query = normalize_for_relevance(f"{query} {provider_query}")
    raw_tokens = [
        token
        for token in re.findall(r"[a-z0-9][a-z0-9.+#-]*", normalized_query)
        if token not in QUERY_STOPWORDS and len(token) > 1
    ]
    tokens = list(dict.fromkeys(raw_tokens))
    # A plan that names its subject in several words ("ember lattice", "halvorsen kite")
    # cannot be matched term by term: the words as a phrase reject pages that answer
    # ("Halvorsen delays the Kite again"), and the words one by one change what coverage
    # rewards (measured: reaction pages outranked reviews). Such a plan leaves the subject
    # to the query's own words, as one made only of several-word terms always did; keeping
    # its one-word terms alone let "kiln" reject a review roundup that named the others.
    planned = subject_terms or []
    subject = (
        []
        if any(len(term.split()) > 1 for term in planned)
        else [term for term in planned if term in tokens]
    )
    aliases: list[str] = []
    seen: set[str] = set()
    # A term the plan names as the subject is one even when it is a year.
    for token in dict.fromkeys([*_topic_terms(tokens), *subject]):
        for alias in expanded_aliases(token):
            if alias not in seen:
                aliases.append(alias)
                seen.add(alias)
    if requires_freshness is None:
        requires_freshness = bool(
            re.search(
                r"\b(latest|current|currently|recent|recently|today|news|updates|"
                r"newest|right now|upcoming|this week)\b",
                query,
                re.IGNORECASE,
            )
        )
    wording = [query, provider_query, *(phrases or [])]
    return QueryRelevanceProfile(
        query=query,
        provider_query=provider_query,
        terms=tokens,
        aliases=aliases,
        requires_freshness=requires_freshness,
        subject_terms=subject,
        entity_terms=_entity_terms(" ".join([query, *(phrases or [])])),
        phrases=list(dict.fromkeys(" ".join(_words(text)) for text in wording if _words(text))),
        identity_phrases=identity_phrases(" ".join([query, *(phrases or [])])),
    )


_QUOTED_PHRASE = re.compile(r"[\"'\u2018\u201c]([^\"'\u2019\u201d\n]{3,60})[\"'\u2019\u201d]")


def quoted_phrases(text: str) -> list[str]:
    """Runs of two to six words the user put in quotes: the name of something."""

    found = []
    for match in _QUOTED_PHRASE.finditer(text or ""):
        words = _words(match.group(1))
        if 2 <= len(words) <= 6 and _content_count(words) >= 2:
            found.append(" ".join(words))
    return list(dict.fromkeys(found))


def identity_phrases(text: str) -> list[str]:
    """Multiword names the user marked as one name by putting them in quotes.

    Only quotes count: words that merely stand next to each other ("the halvorsen kite")
    often appear apart on the right pages ("Halvorsen delays the Kite"), and lowering those
    cost answers in evaluation.
    """

    return quoted_phrases(text)


def _phrase_stem(words: list[str]) -> str:
    """The phrase without separators, its last word cut to a stem so plurals still match."""

    last = words[-1]
    if len(last) > 4 and last.endswith("ies"):
        last = last[:-3]
    elif len(last) > 4 and last.endswith("es"):
        last = last[:-2]
    elif len(last) > 3 and last.endswith("s") and not last.endswith("ss"):
        last = last[:-1]
    return compact(" ".join([*words[:-1], last]))


def holds_identity_phrase(profile: QueryRelevanceProfile, text: str) -> bool:
    squashed = compact(text)
    return any(_phrase_stem(phrase.split()) in squashed for phrase in profile.identity_phrases)


#: Taken off a result that has only the separate words of a multiword name others hold.
_LACKS_PHRASE_PENALTY = 4.0


def _with_identity_preference(
    profile: QueryRelevanceProfile, results: list[SearchResult]
) -> list[SearchResult]:
    """Lower results that share a multiword name's words but not the name itself.

    "Mistral Vibe ... coding agent" has both words of "vibe coding" and is about something
    else. Applied only when at least two results do hold the name, so a pool that phrases
    it differently is never emptied by this.
    """

    if not profile.identity_phrases or len(results) < 3:
        return results
    holds = [
        holds_identity_phrase(profile, f"{result.title} {result.url} {result.snippet or ''}")
        for result in results
    ]
    if sum(holds) < 2:
        return results
    return [
        result
        if held
        else result.model_copy(
            update={
                "relevance_score": result.relevance_score - _LACKS_PHRASE_PENALTY,
                "relevance_reasons": [*result.relevance_reasons, "lacks_phrase"],
            }
        )
        for result, held in zip(results, holds, strict=True)
    ]


def _entity_terms(query: str) -> list[str]:
    """Names in the user's own wording: capitalised words, or words with digits
    or symbols, other than the word a sentence happens to start with."""

    names: list[str] = []
    for word in re.findall(r"[A-Za-z0-9][A-Za-z0-9.+#'-]*", query or ""):
        bare = compact(word)
        if len(bare) < 3 or bare in _SENTENCE_OPENERS:
            continue
        if word[0].isupper() or re.search(r"[0-9.+#]", word[1:]):
            if bare not in names:
                names.append(bare)
    return names


def _full_names(text: str) -> list[list[str]]:
    """Names of two or more words: "Tom Hanks", "New York"."""

    names = []
    for found in re.finditer(r"(?<![\w.])[A-Z][\w'-]+(?: [A-Z0-9][\w'-]*)+", text or ""):
        words = [compact(word) for word in found[0].split()]
        if not found.start() and words[0] in _SENTENCE_OPENERS:
            del words[0]
        if len(words) > 1:
            names.append(words)
    return names


def _holds_the_names(names: list[list[str]], text: str) -> bool:
    """A page about "Talking Tom" has the first word of "Tom Hanks" and nothing to do with him."""

    squashed = compact(text)
    return all(any(word in squashed for word in name[1:] if word) for name in names)


#: "Nestle CEO" and "Brazil GDP" are about Nestle and Brazil.
_BEFORE_LETTERS = re.compile(r"\b([A-Z][\w'-]*[a-z](?: [A-Z][\w'-]*[a-z])*) [A-Z]{2,5}\b")


def is_the_subject(profile: QueryRelevanceProfile, title: str) -> bool:
    """Whether an article is about the very person, place or thing that the question names."""

    names = {"".join(name) for name in _full_names(profile.query)}
    names |= {"".join(name) for name in _full_names(profile.provider_query)}
    names |= {compact(name) for name in _BEFORE_LETTERS.findall(profile.provider_query)}
    return compact(title.removesuffix(" - Wikipedia")) in (
        names or set(profile.entity_terms)
    ) and not _only_the_country(profile, title)


def _only_the_country(profile: QueryRelevanceProfile, title: str) -> bool:
    """The article "India" says nothing about returning shoes. It was found because Neo added
    the person's country to the question. And "Visa requirements for Thai citizens" is not for
    somebody from India who wants to go there."""

    if profile.home is None:
        return False
    title, home = title.removesuffix(" - Wikipedia"), profile.home.removeprefix("the ")
    whose = re.match(r"Visa requirements for ([\w -]{3,40}) citizens", title, re.I)
    if whose is not None:
        return compact(whose[1])[:3] != compact(home)[:3]
    return compact(title) == compact(home)


_OFFICIAL = re.compile(r"(?:^|\.)(?:(?:gov|mil|gouv|gob|govt|go)\.(?P<land>[a-z]{2})|gov|mil)$")


def _official_elsewhere(profile: QueryRelevanceProfile, url: str) -> bool:
    """A page of another country's government: a form of Northern Ireland gets nobody in India
    a driving licence. Not for a question about going there, which ends in "from India"."""

    if profile.home is None or profile.query.endswith(f" from {profile.home}"):
        return False
    site = _OFFICIAL.search((urlparse(url).hostname or "").casefold())
    if site is None or (own := places.code_of(profile.home)) is None:
        return False
    return {"UK": "GB"}.get(whose := (site["land"] or "us").upper(), whose) != own


def holds_a_name(profile: QueryRelevanceProfile, *texts: str) -> bool:
    """Whether a text names what the question names: a wage in the Netherlands is no answer for
    India. True for every text when the question names nothing.
    """

    asked = profile.query
    full = _full_names(asked)
    names = [name[-1] for name in full]
    # The opening word has a capital in any case. In small letters only a country is a name:
    # "nice" and "reading" are cities too.
    names += [compact(word) for word in re.findall(r"(?<=\s)[A-Z][^\W\d_]{3,}", asked)]
    names += [
        compact(word) for word in re.findall(r"[^\W\d_]{4,}", asked) if places.known_country(word)
    ]
    # "Goa" stands in "goal" too, so a short one is looked for as a word.
    short = [
        word for word in re.findall(r"(?<=\s)[A-Z][a-z]{1,2}\b", asked)
        if word.lower() not in NON_DISCRIMINATIVE_TERMS | QUERY_STOPWORDS
        and not any(word.lower() in name for name in full)
    ]  # fmt: skip
    if not names and not short:
        return True
    text = " ".join(texts)
    squashed = compact(text)
    return any(name in squashed for name in names) or any(
        re.search(rf"(?<!\w){word}(?!\w)", text, re.I) for word in short
    )


def minimum_term_hits_for(profile: QueryRelevanceProfile) -> int:
    """How many query terms a result must contain to be considered on topic.

    Only *discriminative* terms count towards the threshold. "What changed in the
    latest release of <software>?" is about one thing -- the software -- so
    demanding two matches would reject every correct result, because no page
    about it says "changed" or "official" in its title.
    """
    counted = _topic_terms(
        profile.subject_terms
        or [term for term in profile.terms if term not in NON_DISCRIMINATIVE_TERMS]
    )
    # Names the user wrote are part of the subject even when the plan left them
    # out: for "population of <city> vs <city>" a plan naming only "population"
    # let a world-population page through on that one word.
    names = [
        term
        for term in _topic_terms(profile.entity_terms)
        if term in profile.terms and term not in counted
    ]
    return 2 if len(counted) + len(names) >= 3 else 1


_ENOUGH_NAMED = 3


def rank_results(profile: QueryRelevanceProfile, results: list[SearchResult]) -> list[SearchResult]:
    scored = _with_identity_preference(
        profile, _with_phrase_bonus(profile, [score_result(profile, result) for result in results])
    )
    minimum_term_hits = minimum_term_hits_for(profile)
    names = [*_full_names(profile.query), *_full_names(profile.provider_query)]
    relevant = [
        result
        for result in scored
        if result.relevance_score >= MIN_FETCH_RELEVANCE_SCORE
        and has_alias_hit(profile, f"{result.title} {result.url} {result.snippet or ''}")
        and mentions_subject(profile, f"{result.title} {result.url} {result.snippet or ''}")
        and _holds_the_names(names, f"{result.title} {result.url} {result.snippet or ''}")
        and (
            term_hit_count(profile, f"{result.title} {result.url} {result.snippet or ''}")
            >= minimum_term_hits
            # A result repeating a rare run of the user's own words names the thing asked
            # about even when a rewritten query dropped those words.
            or _DISTINCTIVE in result.relevance_reasons
        )
        and not is_low_quality_result(result, profile)
        and not _only_the_country(profile, result.title)
        and not _official_elsewhere(profile, result.url)
        and not (is_video_or_social_result(result) and not _asks_for_video(profile.query))
        and (
            not profile.requires_freshness
            or has_freshness_hit(f"{result.title} {result.url} {result.snippet or ''}")
            or is_news_like_url(result.url)
            or is_primary_source(profile, result.url)
            or bool(result.published_date)
        )
    ]
    # "Opening hours" of anything else are no help with those of the Louvre. Only where enough is
    # left: another language may write the name another way.
    named = [
        result for result in relevant
        if holds_a_name(profile, result.title, result.url, result.snippet or "")
    ]  # fmt: skip
    if len(named) >= _ENOUGH_NAMED:
        relevant = named
    return sorted(relevant, key=lambda result: (-result.relevance_score, result.rank))


def score_result(profile: QueryRelevanceProfile, result: SearchResult) -> SearchResult:
    """General source-quality score: relevance first, then provenance signals.

    No site, brand or country gets a bonus for its name. A source scores higher
    when it is the subject's own site (its name matches a name the user wrote),
    when it is dated -- and recent, if the question needs recent information --
    and, weakly, when it is a public-sector or academic site. Video pages and
    thin or navigational pages score lower.
    """

    reasons: list[str] = []
    score = 0.0
    if has_alias_hit(profile, result.title):
        score += 4.0
        reasons.append("title")
    # How much of what was asked a result names, not only whether it names some of it:
    # without this most on-topic results tied on the fixed bonuses, and the order they
    # were read in was the provider's.
    title_coverage = _coverage(profile, result.title)
    snippet_coverage = _coverage(profile, result.snippet or "")
    if title_coverage or snippet_coverage:
        score += round(3.0 * title_coverage + 1.5 * snippet_coverage, 2)
        reasons.append("coverage")
    if has_alias_hit(profile, f"{result.source} {result.url}"):
        score += 3.0
        reasons.append("url")
    if has_alias_hit(profile, result.snippet or ""):
        score += 4.0
        reasons.append("snippet")
    if has_freshness_hit(f"{result.title} {result.url} {result.snippet or ''}"):
        score += 1.0
        reasons.append("freshness")
    if result.published_date:
        score += 1.0
        reasons.append("date")
        age_days = _age_in_days(result.published_date)
        if profile.requires_freshness and age_days is not None:
            if age_days <= 365:
                score += 1.5
                reasons.append("recent")
            elif age_days > 730:
                score -= 1.5
                reasons.append("stale")
    if is_primary_source(profile, result.url):
        score += 3.0
        reasons.append("primary_source")
    host = urlparse(result.url).hostname or ""
    if public_suffix_class(host) is not None:
        score += 0.5
        reasons.append("institutional")
    if is_video_or_social_result(result) and not _asks_for_video(profile.query):
        score -= 7.0
        reasons.append("video_or_post")
    if is_low_quality_result(result, profile):
        score -= 6.0
        reasons.append("low_quality")
    return result.model_copy(update={"relevance_score": score, "relevance_reasons": reasons})


#: Most a shared phrase adds to a result's score.
_PHRASE_BONUS_MAX = 4.0
#: A run of the user's words is distinctive when at most this share of results repeat it.
_DISTINCTIVE_SHARE = 0.34
_DISTINCTIVE = "distinctive_phrase"


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9][a-z0-9+#]*", (text or "").lower())


def _content_count(words: list[str]) -> int:
    return sum(1 for word in words if word not in QUERY_STOPWORDS and len(word) > 1)


def _longest_shared_run(phrase: list[str], text: list[str]) -> list[str]:
    """The longest run of consecutive words that ``phrase`` and ``text`` share."""

    best: tuple[int, int] = (0, 0)
    previous = [0] * (len(text) + 1)
    for i in range(1, len(phrase) + 1):
        current = [0] * (len(text) + 1)
        for j in range(1, len(text) + 1):
            if phrase[i - 1] == text[j - 1]:
                current[j] = previous[j - 1] + 1
                if current[j] > best[0]:
                    best = (current[j], i)
        previous = current
    length, end = best
    return phrase[end - length : end]


def _contains_run(text: list[str], run: list[str]) -> bool:
    size = len(run)
    return any(text[i : i + size] == run for i in range(len(text) - size + 1))


def _with_phrase_bonus(
    profile: QueryRelevanceProfile, results: list[SearchResult]
) -> list[SearchResult]:
    """Raise results that repeat a run of the user's own words, by how rare the run is.

    A name the user typed ("some new thing everyone mentions") is usually a run of
    ordinary words; the result that repeats it is more likely about that thing than one that
    only shares the words. A run most results share says nothing about which one to read,
    so the bonus shrinks with the share of the pool that contains it.
    """

    phrases = [_words(phrase) for phrase in profile.phrases]
    phrases = [phrase for phrase in phrases if _content_count(phrase) >= 2]
    if not phrases or not results:
        return results
    texts = [_words(f"{result.title} {result.snippet or ''}") for result in results]
    runs: list[list[str]] = []
    for text in texts:
        best: list[str] = []
        for phrase in phrases:
            run = _longest_shared_run(phrase, text)
            if _content_count(run) > _content_count(best):
                best = run
        runs.append(best if _content_count(best) >= 2 else [])
    updated = []
    for result, run in zip(results, runs, strict=True):
        if not run:
            updated.append(result)
            continue
        share = sum(1 for text in texts if _contains_run(text, run)) / len(texts)
        bonus = round(min(_PHRASE_BONUS_MAX, 1.5 * _content_count(run)) * (1.0 - share), 2)
        if bonus <= 0:
            updated.append(result)
            continue
        reasons = [*result.relevance_reasons, "phrase"]
        if share <= _DISTINCTIVE_SHARE:
            reasons.append(_DISTINCTIVE)
        updated.append(
            result.model_copy(
                update={
                    "relevance_score": result.relevance_score + bonus,
                    "relevance_reasons": reasons,
                }
            )
        )
    return updated


def _coverage(profile: QueryRelevanceProfile, text: str) -> float:
    """Share of the question's topic terms (and the names the user wrote) that ``text`` names."""

    terms = _topic_terms(
        profile.subject_terms
        or [term for term in profile.terms if term not in NON_DISCRIMINATIVE_TERMS]
    )
    terms = list(dict.fromkeys([*terms, *(t for t in profile.entity_terms if t in profile.terms)]))
    if not terms or not text:
        return 0.0
    normalized = normalize_for_relevance(text)
    squashed = compact(text)
    hits = sum(
        1
        for term in terms
        if any(
            form in normalized or (len(form) >= 4 and compact(form) in squashed)
            for form in expanded_aliases(term)
        )
    )
    return hits / len(terms)


def diversify_by_title(results: list[SearchResult], *, weight: float = 0.35) -> list[SearchResult]:
    """The same results, reordered so near-duplicate titles do not all come first.

    Greedy: each next result is the one whose score, relative to the best, minus its title's
    similarity to titles already placed, is highest. Nothing is dropped, and ties keep the
    ranking's order, so the reordering is deterministic.
    """

    if len(results) < 3:
        return list(results)
    top = max(result.relevance_score for result in results) or 1.0
    remaining = list(enumerate(results))
    placed: list[set[str]] = []
    ordered: list[SearchResult] = []
    while remaining:

        def value(item: tuple[int, SearchResult]) -> tuple[float, int]:
            index, result = item
            words = set(_words(result.title)) - QUERY_STOPWORDS
            similarity = max(
                (len(words & other) / len(words | other) for other in placed if words | other),
                default=0.0,
            )
            return (result.relevance_score / top - weight * similarity, -index)

        best = max(remaining, key=value)
        remaining.remove(best)
        ordered.append(best[1])
        placed.append(set(_words(best[1].title)) - QUERY_STOPWORDS)
    return ordered


def _asks_for_video(query: str) -> bool:
    return bool(re.search(r"\b(video|videos|trailer|clip|clips|watch)\b", query, re.IGNORECASE))


def _age_in_days(published: str) -> int | None:
    """Days since a published date in common formats, or ``None`` if unreadable."""

    text = (published or "").strip()
    if not text:
        return None
    candidates = [text[:10], text[:19], text]
    for candidate in candidates:
        for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%b %d, %Y", "%d %b %Y", "%B %d, %Y"):
            try:
                published_at = datetime.strptime(candidate, fmt).replace(tzinfo=UTC)
            except ValueError:
                continue
            return max(0, (datetime.now(UTC) - published_at).days)
    return None


#: Wording of pages that stand between a reader and the content: bot checks, script
#: walls, sign-in walls and refusals. Only looked for on short pages, so an article that
#: mentions a captcha is never mistaken for one.
_ACCESS_BARRIERS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "challenge",
        re.compile(
            r"\b(?:verify|confirm)(?:ing)?\s+(?:that\s+)?you(?:'re| are)\s+(?:a\s+)?human\b|"
            r"\bare you a robot\b|\bcaptcha\b|\bclient challenge\b|"
            r"\bchecking (?:your browser|if the site connection is secure)\b|"
            r"\bunusual traffic\b|\bpress\s+(?:and|&)\s+hold\b|"
            r"\bbot (?:check|protection|detection)\b|"
            r"\bsecurity check\b|\bjust a moment\b",
            re.IGNORECASE,
        ),
    ),
    (
        "javascript",
        re.compile(
            r"\b(?:enable|turn on|activate)\s+javascript\b|"
            r"\bjavascript\s+(?:is\s+)?(?:disabled|required|must be enabled|is not enabled)\b|"
            r"\brequires?\s+javascript\b",
            re.IGNORECASE,
        ),
    ),
    (
        "denied",
        re.compile(
            r"\baccess (?:denied|forbidden)\b|\b403 forbidden\b|"
            r"\byou (?:don't|do not) have permission\b|\bnot authori[sz]ed to (?:view|access)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "login",
        re.compile(
            r"\b(?:sign|log)\s*in\s+(?:to (?:continue|view|read|see)|required)\b|"
            r"\b(?:create an account|subscribe) to (?:continue|read|keep reading)\b",
            re.IGNORECASE,
        ),
    ),
)
#: A page this short with barrier wording is a barrier, whatever else it says.
_BARRIER_SHORT_CHARS = 600
#: Up to this length, barrier wording counts only on a page that does not name the subject:
#: a short article that mentions a captcha is still an article.
_BARRIER_MAX_CHARS = 2_000


def access_barrier(text: str, *, names_subject: bool = False) -> str | None:
    """Which kind of barrier a short page is (bot check, script wall, refusal, sign-in), if any."""

    body = (text or "").strip()
    if not body or len(body) > _BARRIER_MAX_CHARS:
        return None
    if names_subject and len(body) > _BARRIER_SHORT_CHARS:
        return None
    for kind, pattern in _ACCESS_BARRIERS:
        if pattern.search(body):
            return kind
    return None


def page_usability(profile: QueryRelevanceProfile, result: SearchResult, page: FetchedPage) -> str:
    """``"usable"``, or why a fetched page cannot serve as evidence for this question.

    A successful request is not a successful read: a bot check, a sign-in wall or a page
    about something else answers with HTTP 200 like any other. Reasons: ``http_<status>``,
    ``timeout``, ``unreadable``, ``empty``, ``challenge``, ``javascript``, ``denied``,
    ``login``, ``language``, ``navigation``, ``off_topic`` and ``not_current``.
    """

    if not page.fetched or page.error:
        error = (page.error or "").lower()
        if page.http_status:
            return f"http_{page.http_status}"
        if "timed out" in error:
            return "timeout"
        return "unreadable"
    text = page.text or ""
    if len(text.strip()) < MIN_READABLE_TEXT_CHARS:
        return "empty"
    body = text[:20_000]
    # The subject has to be in the page's own text: a title or address that names it
    # belongs to the search result, and a shell, a wall or an index page carries it too.
    names_subject = has_alias_hit(profile, body) and mentions_subject(profile, body)
    barrier = access_barrier(text, names_subject=names_subject)
    if barrier:
        return barrier
    if is_language_mismatch(profile.query, text):
        return "language"
    if is_low_quality_page(page, profile):
        return "navigation"
    if not names_subject:
        return "off_topic"
    page_text = f"{page.title or ''} {page.url} {page.text[:8000]}"
    score = float(result.relevance_score)
    if has_alias_hit(profile, page.title or ""):
        score += 3.0
    if has_alias_hit(profile, page_text):
        score += 4.0
    if has_freshness_hit(page_text) or is_news_like_url(page.url):
        score += 2.0
    if profile.requires_freshness and not (
        has_freshness_hit(page_text)
        or is_news_like_url(page.url)
        or is_primary_source(profile, page.url)
        or result.published_date
    ):
        return "not_current"
    if score < MIN_CONTEXT_RELEVANCE_SCORE:
        return "off_topic"
    return "usable"


#: So many terms, and a site that lists every page with some of them, find a cricketer and a
#: bank robbery for "chest pain, left arm hurts".
_MANY_TERMS = 3
_MOST_OF_THEM = 0.75


def about_the_question(profile: QueryRelevanceProfile, result: SearchResult, text: str) -> bool:
    """Whether a page of a site that only matches words is about what was asked.

    Its title names some of it, or one paragraph names most of it. The words scattered over a
    long article say nothing.
    """

    terms = _topic_terms(
        profile.subject_terms
        or [term for term in profile.terms if term not in NON_DISCRIMINATIVE_TERMS]
    )
    if len(terms) < _MANY_TERMS or _coverage(profile, result.title) > 0:
        return True
    parts = [result.snippet or "", *re.split(r"\n+", text[:200_000])]
    return any(_coverage(profile, part[:3_000]) >= _MOST_OF_THEM for part in parts)


def relevant_fetched_page(
    profile: QueryRelevanceProfile,
    result: SearchResult,
    page: FetchedPage,
) -> FetchedPage | None:
    return page if page_usability(profile, result, page) == "usable" else None


def expanded_aliases(token: str) -> list[str]:
    """A term and its singular, for a plain English plural.

    Matching is by substring, so the singular also finds the plural: asked for
    "phones", a page titled "the best cheap phone" is on topic. Separator
    differences are handled in ``has_alias_hit`` rather than by a list of
    known spellings.
    """

    if len(token) >= 4 and token.endswith("s") and not token.endswith(("ss", "us", "is")):
        return [token, token[:-1]]
    return [token]


def has_alias_hit(profile: QueryRelevanceProfile, value: str) -> bool:
    normalized = normalize_for_relevance(value)
    if any(alias in normalized for alias in profile.aliases):
        return True
    # A hyphenated, a spaced and a run-together spelling of one name are the
    # same name, and so are a dotted and an undotted one. Compare with
    # separators removed.
    squashed = compact(value)
    return any(
        len(form) >= 4 and form in squashed for form in (compact(a) for a in profile.aliases)
    )


def term_hit_count(profile: QueryRelevanceProfile, value: str) -> int:
    normalized = normalize_for_relevance(value)
    counted = {*_topic_terms(profile.terms), *profile.subject_terms}
    return sum(1 for term in counted if any(form in normalized for form in expanded_aliases(term)))


def mentions_subject(profile: QueryRelevanceProfile, value: str) -> bool:
    """Whether a result names the subject the search plan identified.

    The plan's subject terms are the words a correct result's title would
    contain. Without this a result could reach the hit threshold on side words
    alone: "mobile" from "best budget mobile phones" let an identity-card page
    about updating a registered mobile number through.
    """

    if not profile.subject_terms:
        return True
    normalized = normalize_for_relevance(value)
    squashed = compact(value)
    for term in profile.subject_terms:
        for form in expanded_aliases(term):
            if form in normalized or (len(form) >= 4 and compact(form) in squashed):
                return True
    return False


_YEAR_TERM = re.compile(r"(?:19|20)\d{2}")


def _topic_terms(terms: list[str]) -> list[str]:
    """The terms that say what a result is about, leaving out bare years.

    A year says when, not what: nearly every page published this year mentions
    it, so it counted as a topic match for any question that named the year --
    an identity-card page passed for "best budget mobile phones 2026" on
    "mobile" and "2026". A question whose only subject is a year keeps it.
    """

    topical = [term for term in terms if not _YEAR_TERM.fullmatch(term)]
    return topical or list(terms)


def has_freshness_hit(value: str) -> bool:
    normalized = normalize_for_relevance(value)
    if re.search(r"\b20[2-9][0-9]\b", normalized):
        return True
    return any(term in normalized for term in FRESHNESS_TERMS)


def is_news_like_url(url: str) -> bool:
    normalized = normalize_for_relevance(url)
    return any(
        part in normalized
        for part in (
            "/news",
            "newsroom",
            "/blog",
            "/releases",
            "/package/",
            "/articles/",
            "/explore/articles/",
        )
    )


def is_primary_source(profile: QueryRelevanceProfile, url: str) -> bool:
    """Whether ``url`` belongs to the subject itself: its site name contains a
    name the user wrote. Compared with separators removed, so a hyphenated or
    dotted site name still matches. No list of sites is involved."""

    if not profile.entity_terms:
        return False
    host = urlparse(url).hostname or ""
    site = compact(host_group(host.lower().removeprefix("www.")))
    return any(len(term) >= 3 and term in site for term in profile.entity_terms)


def is_low_quality_result(
    result: SearchResult, profile: QueryRelevanceProfile | None = None
) -> bool:
    """Navigation, account and search pages; a bare home page unless it is the
    subject's own site, where the home page often is the answer."""

    parsed = urlparse(result.url)
    path = parsed.path.lower().strip("/")
    if path in {"", "home"} and not (
        profile is not None and is_primary_source(profile, result.url)
    ):
        return True
    low_quality_parts = (
        "/account",
        "/help",
        "/login",
        "/r.php",
        "/search",
        "/signin",
        "/signup",
        "wallpapers",
    )
    return any(part in result.url.lower() for part in low_quality_parts)


def is_video_or_social_result(result: SearchResult) -> bool:
    """A video or short-post page, recognised by the shape of its URL."""

    return bool(_VIDEO_OR_POST_URL.search(result.url))


def is_low_quality_page(page: FetchedPage, profile: QueryRelevanceProfile | None = None) -> bool:
    """A bare home page or a page that is mostly navigation with nothing that
    looks like evidence (no dates, figures or versions, nothing recent)."""

    parsed = urlparse(page.url)
    path = parsed.path.lower().strip("/")
    if path in {"", "home"} and not is_news_like_url(page.url):
        if not (profile is not None and is_primary_source(profile, page.url)):
            return True
    text = normalize_for_relevance(page.text[:1200])
    navigation_terms = sum(
        1
        for term in (
            "login",
            "sign up",
            "subscribe",
            "privacy policy",
            "terms",
            "menu",
            "follow us",
        )
        if term in text
    )
    has_evidence_signal = has_freshness_hit(page.text) or bool(
        re.search(r"\b(?:19|20)\d{2}\b|\b\d+(?:\.\d+)+\b", page.text[:4000])
    )
    return navigation_terms >= 4 and not has_evidence_signal


def is_language_mismatch(query: str, text: str) -> bool:
    if not query.isascii():
        return False
    sample = text[:2000]
    if not sample:
        return True
    ascii_count = sum(1 for char in sample if char.isascii())
    return ascii_count / len(sample) < 0.65


def normalize_for_relevance(value: str) -> str:
    normalized = value.lower()
    normalized = re.sub(r"[^a-z0-9./+#-]+", " ", normalized)
    return normalized

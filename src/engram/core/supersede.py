"""Detect when a newly captured fact retires one already in recall.

Without this, a promoted fact is true forever. The world moves - a tool is
uninstalled, a preference changes - and the store keeps asserting the old
answer to every session that asks. That is worse than an empty store, because
an agent has no way to know the confident answer is stale.

Three signals are treated as contradiction, all deliberately narrow:

* **value divergence** - the same subject carrying a different value, whether a
  precise one (a VAT number, a date, an identifier) or a plain substitution
  where two facts share only their sentence frame and disagree on the subject
  itself. :mod:`engram.core.dedup` finds both.
* **exclusive-role collision** - both facts claim a role only one thing can hold
  ("primary", "sole", "default") and they share a distinctive subject token.
* **removal** - the new fact says something is gone ("removed", "uninstalled",
  "no longer") and an older fact still speaks of it. This one needs no marker on
  the older fact, because a fact that merely *mentions* a deleted tool is
  already wrong.

Each is read against the clause that makes the claim, and only counts when both
facts name the same subject - the words a personal store is *framed* in ("the
user prefers...") are shared by everything and prove nothing. A removal reaches
past its clause only when it opens a sentence without naming what is gone ("It
was removed", "The skill was removed"), and then looks to the sentence before.
After a comma, where an "it" could be several things, it retires nothing: a
stale fact left standing costs less than a true one pulled from recall.

Anything subtler is left alone. A false contradiction pulls a true fact out of
recall, so three things bound the damage:

* **authority** - only a promoted fact may retire another. Capture files what a
  newcomer *would* retire on its own review envelope and touches nothing else,
  so an unreviewed harvest cannot overrule a human's decision.
* **a cap** - one fact retiring more than :data:`MAX_SUPERSEDES` others is a
  broken rule, not a discovery, and is held back whole for :mod:`engram.health`
  to report. An explicit revocation of a whole class is the exception.
* **reversibility** - the retired record keeps who retired it, when and why, so
  ``engram restore`` puts it back without anyone reading YAML by hand.

Deliberately out of reach: a compound fact that is only *partly* stale. A list
of five tools where one was uninstalled is retired whole, because engram cannot
edit the user's sentence for them - it can only stop asserting it and ask.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import re
from collections.abc import Callable
from dataclasses import dataclass

from engram.core import atomic, dedup, semantic, tiers
from engram.core.locking import store_lock
from engram.core.schema import Kind, Memory, Status
from engram.core.store import MarkdownStore, Store

# One fact correcting another is ordinary; one fact correcting a dozen is a
# matching rule that has stopped discriminating. The cap turns that from a
# silent mass retirement into something a human is told about.
MAX_SUPERSEDES = 3

# Kinds a single fact can plausibly be about at once. Harvest labels the same
# sentence about a tool `tooling` or `infra` depending on how it was phrased, so
# those two are read as one; everything else has to match. A note filed as a
# constraint has no business retiring a preference.
_INTERCHANGEABLE = frozenset({Kind.tooling, Kind.infra})

# Words that assert a role only one filler can occupy at a time. Closing a
# compound ("read-only"), "only" limits a scope; in "one-and-only" it still claims.
_EXCLUSIVE = re.compile(
    r"(?i)\b(?:primary|sole|(?:(?<!-)|(?<=\band-))only|main|default|preferred|current|currently"
    r"|replaces?|replaced|replacing|supersedes?|instead)\b"
)

# A claim that something is gone. Only ever read on the *new* fact - it is the
# one reporting the change, and it retires whatever still speaks of the subject.
# Written as code (``@deprecated``) the signal names a tag. Its wording says
# where to look: a state is said of what stands before it, an act of either side.
_STATE = (
    r"installed|exists?|available|present|needed|supported|maintained|active|running"
    r"|configured|recommended|enabled|required"
)
_REMOVAL = re.compile(
    r"(?i)(?<![@`\w])(?:"
    rf"(?P<state>no\s+longer(?:\s+\w+ly)?\s+(?:{_STATE})|not\s+installed|gone)"
    r"|(?P<open>no\s+longer)"
    r"|(?P<act>removed|removal|uninstalled|deleted|dropped|retired|deprecated|decommissioned)"
    r")\b"
)
_CODE = re.compile(r"`[^`]*`")

# A removal is read inside its own sentence. A sentence starts on a capital or a
# backticked name, so a version ("v. 2") or a title ("Dr. Smith") does not end one.
_TITLES = ("Dr", "Mr", "Mrs", "Ms", "St", "Inc", "Ltd", "vs")
_SENTENCE_END = re.compile(
    "".join(rf"(?<!\b{title}\.)" for title in _TITLES) + r"(?<=[.!?])[)\"']?\s+(?=[A-Z`])"
)

# Words that may stand between a subject and its removal without naming anything.
_BE = r"is|are|was|were|be|been|being|got"
_FILLER = (
    rf"(?:(?:{_BE}|has|have|had|\w+ly|already|now|since|just|also|then|later|long|both|all)\s+)*"
)
_BE_WORD = re.compile(rf"(?i)\b(?:{_BE})\b")

# "a host that no longer exists" reports the host gone, not the sentence around it.
_RELATIVE = re.compile(rf"(?i)\b(?:that|which|who)\s+(?P<run>{_FILLER})$")
_DETERMINER = re.compile(
    r"(?i)\b(?:an?|the|this|that|these|those|some|any|each|every|all"
    r"|my|your|its|their|his|her|our)\b"
)

# A removal that does not name its subject leaves that to the sentence before it:
# "It was removed", "It's gone", "The skill was removed" once a skill is introduced.
_BACKWARD_SUBJECT = re.compile(
    r"(?i)(?:(?:\b(?P<part>\w+)\s+of\s+)?\b(?:it|they|them|these|those)(?:['\u2019](?:s|re))?\s+"
    r"|^\s*(?:this|both)\s+"
    r"|\b(?:the|this|that|these|those)\s+(?P<noun>\w+)\s+"
    rf"|^\s*(?:(?:and|but|or|then)\s+)?(?=.*\b(?:{_BE})\b))(?P<run>{_FILLER})$"
)
_WHOLE = frozenset({"all", "both", "each"})
_NOT_A_VERB = r"because|since|when|after|before|as|and|but|so|if|while|until|once|though"
_PRONOUN = r"(?:(?:all|both|each)\s+of\s+)?(?:it|them)"
_BACKWARD_OBJECT = {
    "act": re.compile(rf"(?i)\s+{_PRONOUN}\b"),
    "open": re.compile(rf"(?i)\s+(?!(?:{_NOT_A_VERB})\b)\w+\s+{_PRONOUN}\b"),
}
_COORDINATED = re.compile(rf"(?i)\s*(?:and|or|then)\s+{_FILLER}")

# A sentence states more than one thing. "prefers strict formatting, specifically
# the removal of em dashes" reports a removal of punctuation and a preference
# about formatting, and only the first is a claim that anything is gone. Reading
# the signal against its own clause is what keeps the removal about what it
# names rather than about every word standing near it.
_CLAUSE = re.compile(r"[,;:]")

# Retiring a whole class of facts at once is a real thing to say, so the cap
# yields to a fact that says it: the quantifier has to sit in the same clause as
# the removal, or "all" anywhere in a sentence would reopen the floodgate.
_QUANTIFIER = re.compile(r"(?i)\b(?:all|every|everything|any|none|entire|whole)\b")


def _comparable(a: Kind, b: Kind) -> bool:
    return a is b or {a, b} <= _INTERCHANGEABLE


def _revokes_a_class(fact: str) -> bool:
    return any(_QUANTIFIER.search(clause) for clause, _ in _removal_clauses(fact))


def _clauses(text: str, signal: re.Pattern[str]) -> list[str]:
    """The parts of ``text`` that carry ``signal`` - where its claim is made."""
    return [part for part in _CLAUSE.split(text) if signal.search(part)]


def _prose(text: str) -> str:
    """``text`` with its code spans kept as names: what one quotes claims nothing."""
    return _CODE.sub(lambda span: _CLAUSE.sub(" ", _REMOVAL.sub(" ", span.group())), text)


def _removal_clauses(text: str) -> list[tuple[str, str]]:
    """Each clause reporting a removal, beside the words it can refer back to.

    Only a clause that opens its sentence has any: the sentence before. After a
    comma an "it" could be several things, so nothing is offered.
    """
    sentences = [_CLAUSE.split(sentence) for sentence in _SENTENCE_END.split(_prose(text))]
    return [
        (clause, " ".join(sentences[n - 1]) if n and not k else "")
        for n, clauses in enumerate(sentences)
        for k, clause in enumerate(clauses)
        if _REMOVAL.search(clause)
    ]


@dataclass(frozen=True)
class _Removal:
    """One removal signal, how it is worded, and its clause on either side of it."""

    before: str
    wording: str
    after: str


def _removals(clause: str) -> list[_Removal]:
    found = list(_REMOVAL.finditer(clause))
    cuts = [0, *(edge for match in found for edge in match.span()), len(clause)]
    gaps = [clause[a:b] for a, b in zip(cuts[::2], cuts[1::2], strict=True)]
    return [
        _Removal(gaps[n], match.lastgroup or "", gaps[n + 1]) for n, match in enumerate(found)
    ]


def _reported_gone(text: str) -> list[str]:
    """What each removal in ``text`` is said of."""
    return [
        said for clause, earlier in _removal_clauses(text) for said in _readings(clause, earlier)
    ]


def _readings(clause: str, earlier: str) -> list[str]:
    removals = _removals(clause)
    whole = " ".join([*(r.before for r in removals[:1]), *(r.after for r in removals)])
    return [
        _reading(removal, earlier, whole)
        for n, removal in enumerate(removals)
        if not (n and _COORDINATED.fullmatch(removal.before))
    ]


def _reading(removal: _Removal, earlier: str, whole: str) -> str:
    described = _described(removal, earlier)
    if described is not None:
        return described
    return f"{_antecedent(removal, earlier)} {whole}"


def _passive(removal: _Removal, run: str) -> bool:
    """Whether the removal is said of its grammatical subject."""
    return removal.wording == "state" or _BE_WORD.search(run) is not None


def _noun_phrase(text: str) -> str:
    """The last noun phrase of ``text``: from its nearest determiner, or all of it."""
    determiners = list(_DETERMINER.finditer(text))
    return text[determiners[-1].start() :] if determiners else text


def _described(removal: _Removal, earlier: str) -> str | None:
    """What a removal inside a relative clause speaks for, or ``None`` outside one.

    "A script that removed X" reports X gone; any other wording reports the noun
    phrase the clause describes, which a sentence opening on "That" finds in
    ``earlier``.
    """
    relative = _RELATIVE.search(removal.before)
    if relative is None:
        return None
    if removal.wording == "act" and not _passive(removal, relative["run"]):
        return removal.after
    antecedent = removal.before[: relative.start()]
    return f"{_noun_phrase(antecedent if antecedent.strip() else earlier)} {removal.after}"


def _antecedent(removal: _Removal, earlier: str) -> str:
    """What ``earlier`` supplies when a removal does not itself name what is gone."""
    pronoun = _BACKWARD_OBJECT.get(removal.wording)
    if pronoun is not None and pronoun.match(removal.after):
        return earlier
    subject = _BACKWARD_SUBJECT.search(removal.before)
    if subject is None or not _passive(removal, subject["run"]):
        return ""
    if subject["part"] and subject["part"].lower() not in _WHOLE:
        return ""
    return _introduced(subject["noun"], earlier) if subject["noun"] else earlier


def _introduced(noun: str, earlier: str) -> str:
    """The phrase of ``earlier`` that introduced ``noun``, or nothing if none did."""
    named = dedup.subject_tokens(noun)
    upto = [
        earlier[: word.end()]
        for word in re.finditer(r"\S+", earlier)
        if named and named <= dedup.subject_tokens(word.group())
    ]
    return _noun_phrase(upto[-1]) if upto else ""


def _shared_subject(a: str, b: str) -> str | None:
    """The subject both texts name, or ``None`` if they only share a frame.

    One shared word is enough when it is distinctive; anything shorter has to be
    corroborated, because a short word is common enough to be coincidence.
    """
    shared = dedup.subject_tokens(a) & dedup.subject_tokens(b)
    if not shared:
        return None
    longest = max(shared, key=len)
    if len(longest) >= dedup.MIN_ANCHOR_LEN or len(shared) > 1:
        return longest
    return None


def contradicts(
    new_fact: str,
    old_fact: str,
    *,
    judge: Callable[[str, str], str | None] | None = None,
) -> str | None:
    """Why ``new_fact`` retires ``old_fact``, or ``None`` if they can coexist.

    ``judge`` is consulted only once every lexical rule has declined. Those rules
    require a shared subject, so a pair that disagrees in meaning while sharing
    almost no wording reaches here as a false negative; the model is the only
    thing that can see it. Absent or unreachable, the lexical answer stands.
    """
    verdict = dedup.compare(new_fact, old_fact)
    if verdict == "duplicate":
        return None
    if verdict == "conflict":
        return "the same subject carries a different value"
    for gone in _reported_gone(new_fact):
        # The whole old fact is fair game here: one that merely *mentions* a
        # thing reported gone is already wrong, wherever it mentions it.
        subject = _shared_subject(gone, old_fact)
        if subject is not None:
            return f"{subject!r} is reported gone, but this fact still asserts it"
    for clause in _clauses(new_fact, _EXCLUSIVE):
        for held in _clauses(old_fact, _EXCLUSIVE):
            subject = _shared_subject(clause, held)
            if subject is not None:
                return f"both claim an exclusive role for {subject!r}"
    return semantic.consult(new_fact, old_fact, judge=judge)


@dataclass(frozen=True)
class Verdict:
    """What a fact would retire, and whether it is allowed to.

    ``anomaly`` is set when the finding is too large to be believed. It is never
    a partial result: over the cap, nothing is retired at all, because the one
    thing a sweep of that size reliably indicates is a matching rule gone wrong.
    """

    victims: tuple[tuple[str, str], ...] = ()
    anomaly: str = ""

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(memory_id for memory_id, _ in self.victims)


def assess(
    candidate: Memory,
    promoted: list[Memory],
    *,
    judge: Callable[[str, str], str | None] | None = None,
) -> Verdict:
    """Which promoted facts ``candidate`` contradicts, and why.

    Pure: it reads facts and returns a finding. Deciding what may be written on
    the strength of it belongs to :func:`propose` and :func:`apply`.
    """
    found = [
        (existing.id, reason)
        for existing in promoted
        if existing.id != candidate.id
        and _comparable(candidate.kind, existing.kind)
        and (reason := contradicts(candidate.fact, existing.fact, judge=judge)) is not None
    ]
    if len(found) > MAX_SUPERSEDES and not _revokes_a_class(candidate.fact):
        return Verdict(
            anomaly=(
                f"{candidate.id} matches {len(found)} promoted facts, over the cap of "
                f"{MAX_SUPERSEDES}; none retired"
            )
        )
    return Verdict(victims=tuple(found))


def contested(fact: Memory, promoted: list[Memory]) -> bool:
    """Whether ``fact`` and a promoted fact cannot both be in recall.

    Either direction counts: which of the two is the newer evidence is for a
    human to say, so a fact in dispute is never handed back on its own.
    """
    verdict = assess(fact, promoted)
    if verdict.victims or verdict.anomaly:
        return True
    return any(assess(other, [fact]).victims for other in promoted)


def propose(
    store: Store,
    candidate: Memory,
    *,
    promoted: list[Memory] | None = None,
    judge: Callable[[str, str], str | None] | None = None,
) -> Verdict:
    """File what ``candidate`` would retire, as a claim on ``candidate`` itself.

    Capture cannot retire anything: a fact nobody has reviewed carries no
    authority over one a human approved, and a harvest that finds a duplicate of
    a preference must not be able to empty recall of preferences. So the finding
    is written where the decision will be made - the newcomer's own review
    envelope - and the reviewed facts are not touched at all.

    A candidate carrying such an envelope is also, deliberately, one the bridge
    will leave alone: a fact claiming to retire reviewed knowledge is exactly
    the kind that should wait for a human rather than ride an automated sweep.
    """
    root = getattr(store, "root", None)
    lock = store_lock(root) if root is not None else contextlib.nullcontext()
    with lock:
        pool = promoted if promoted is not None else store.list(status=Status.promoted)
        verdict = assess(candidate, pool, judge=judge)
        if verdict.anomaly:
            store.enqueue(candidate, dest="memory.md", reason=f"held back: {verdict.anomaly}")
        elif verdict.victims:
            store.enqueue(
                candidate,
                dest="memory.md",
                reason=f"if promoted, would supersede {', '.join(verdict.ids)}",
            )
    return verdict


def apply(
    store: Store,
    candidate: Memory,
    *,
    promoted: list[Memory] | None = None,
    judge: Callable[[str, str], str | None] | None = None,
    today: dt.date | None = None,
) -> Verdict:
    """Retire every promoted fact ``candidate`` contradicts; report which.

    A retired fact becomes ``superseded``, which drops it out of recall
    immediately, and is filed for review so a human decides whether it is
    re-verified or rejected. Nothing is deleted, and the retirement records who
    did it, so ``engram restore`` can undo the whole sweep from the registry.

    Only a promoted candidate may reach here - see :func:`propose` - which is
    why promotion is the moment this runs.

    Retiring is two writes - drop the fact out of recall, then file it for
    review - and the second failing is the dangerous half. A fact left
    ``superseded`` with no queue entry is gone from recall *and* absent from the
    review set, so nobody is ever asked about it again. The registry write is
    therefore undone if the queue write fails, mirroring the promotion bridge.
    """
    if candidate.status is not Status.promoted:
        raise ValueError(f"{candidate.id or 'candidate'} is {candidate.status.value}, not promoted")
    today = today or dt.date.today()
    root = getattr(store, "root", None)
    lock = store_lock(root) if root is not None else contextlib.nullcontext()
    with lock:
        pool = promoted if promoted is not None else store.list(status=Status.promoted)
        verdict = assess(candidate, pool, judge=judge)
        for memory_id, reason in verdict.victims:
            existing = store.get(memory_id)
            if existing is None:  # pragma: no cover - the lock rules this out
                continue
            retired = existing.model_copy(
                update={
                    "status": Status.superseded,
                    "risk_tier": tiers.TIER_CURATED,
                    "superseded_by": candidate.id,
                    "superseded_at": today,
                    "superseded_reason": reason,
                }
            )
            if isinstance(store, MarkdownStore):
                _, write_result = store.update_with_token(retired)
                undo_token = write_result["undo_token"]
            else:
                store.update(retired)
                undo_token = None
            try:
                store.enqueue(
                    retired, dest="memory.md", reason=f"superseded by {candidate.id}: {reason}"
                )
            except Exception:
                if undo_token is not None and root is not None:
                    atomic.restore_from_bak(undo_token, root=root)
                raise
    return verdict

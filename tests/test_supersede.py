"""Supersession: a newer fact must retire the older one it contradicts.

The failure this guards against is a promoted fact that stays recall-able after
the world moved on, so every future session is served a confident lie.
"""

from __future__ import annotations

import datetime as dt

import pytest

from engram.capture.active import remember, stage
from engram.core import supersede
from engram.core.freshness import effective_confidence
from engram.core.schema import Kind, Memory, Status
from engram.core.store import MarkdownStore
from engram.health import doctor
from engram.recall.rank import rank

# The real pair that went undetected: a tool named as primary, then replaced.
OLD_PRIMARY = "The user currently uses codegraph (colbymchenry) as their primary tool."
NEW_PRIMARY = (
    "Code-graph tooling: codebase-memory is the sole code-graph layer, "
    "replacing codegraph as of 2026-07-28."
)
# The harvested duplicate that retired 151 reviewed facts: it reports a removal,
# but the thing removed is punctuation, not any of the preferences it retired.
DASH_PREFERENCE = (
    "The user prefers strict formatting consistency, specifically the removal "
    "of em/en dashes from documentation."
)


def _promoted(fact: str, **kw) -> Memory:
    return Memory(fact=fact, status=Status.promoted, last_verified=dt.date(2026, 6, 26), **kw)


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------


def test_two_exclusive_claims_about_the_same_thing_contradict():
    assert supersede.contradicts(NEW_PRIMARY, OLD_PRIMARY) is not None


def test_value_divergence_still_counts_as_a_contradiction():
    assert supersede.contradicts("My VAT number is 99999999X", "My VAT number is 12345678A")


def test_a_restatement_is_not_a_contradiction():
    assert (
        supersede.contradicts("I prefer pnpm over npm", "Prefers pnpm over npm for installs")
        is None
    )


def test_unrelated_facts_do_not_contradict():
    assert (
        supersede.contradicts("The user's primary editor is neovim", "The user lives in Cyprus")
        is None
    )


def test_an_exclusive_claim_needs_a_shared_subject_to_contradict():
    """Two 'primary' claims about different things coexist happily."""
    assert (
        supersede.contradicts(
            "The user's primary editor is neovim",
            "The user's primary package manager is pnpm",
        )
        is None
    )


def test_a_removal_retires_a_fact_asserting_the_thing_is_present():
    """The other real miss: nothing claims a role, but one says the tool is gone."""
    assert (
        supersede.contradicts(
            "Both graphify and codegraph (colbymchenry) were removed on 2026-07-28.",
            "The user's system includes a codegraph.",
        )
        is not None
    )


def test_a_removal_retires_a_list_that_still_names_the_removed_tool():
    assert (
        supersede.contradicts(
            "Both graphify and codegraph (colbymchenry) were removed on 2026-07-28.",
            "User has developed or uses custom tools named Repokernel, engram, "
            "CodeGraph, RTK, and caveman",
        )
        is not None
    )


def test_a_removal_needs_a_shared_subject_too():
    assert (
        supersede.contradicts(
            "The user uninstalled codegraph this morning",
            "The user's package manager is pnpm",
        )
        is None
    )


def test_a_removal_is_about_the_thing_it_names():
    """The removal clause is the claim; the rest of the sentence is context.

    A preference that mentions removing punctuation from documents says nothing
    about how the user likes their documents formatted, and must not retire the
    fact that says so.
    """
    assert (
        supersede.contradicts(
            DASH_PREFERENCE,
            "The user prefers strict formatting in every document they write.",
        )
        is None
    )


def test_a_removal_does_not_retire_everything_phrased_the_same_way():
    """The failure that emptied recall: one word of shared frame read as a subject."""
    for victim in (
        "The user prefers a clean git history with no merge commits.",
        "The user prefers reviewers to be strict about test coverage.",
        "The user prefers terse, fragment-style prose in conversation.",
    ):
        assert supersede.contradicts(DASH_PREFERENCE, victim) is None, victim


def test_two_preferences_need_a_shared_subject_to_claim_one_role():
    """Both say "prefers" and both name a default. Neither is about the other."""
    assert (
        supersede.contradicts(
            "User prefers autopromote to be explicitly controlled (currently false).",
            "User prefers the xhigh effort level as the default setting.",
        )
        is None
    )


def test_a_marker_fused_into_a_compound_limits_a_scope_and_claims_no_role():
    """Two standing rules about different regions; "only" belongs to the region."""
    first = "User has a standing rule to skip UK-only remote roles."
    second = "User has a standing rule to ignore US-only job listings."
    assert supersede.contradicts(first, second) is None
    assert supersede.contradicts(second, first) is None


def test_a_marker_standing_alone_still_claims_the_role():
    assert (
        supersede.contradicts(
            "Yarn is the only package manager the user allows in new repos.",
            "The user's only package manager is pnpm.",
        )
        is not None
    )


def test_an_emphatic_only_still_claims_the_role():
    assert (
        supersede.contradicts(
            "Yarn is the one-and-only package manager the user allows in new repos.",
            "The user's only package manager is pnpm.",
        )
        is not None
    )


def test_a_role_word_hyphenated_onto_another_word_still_claims_the_role():
    assert (
        supersede.contradicts(
            "The now-default package manager is pnpm.",
            "The user's default package manager is yarn.",
        )
        is not None
    )


def test_an_exclusive_claim_said_of_it_reaches_the_sentence_before():
    assert (
        supersede.contradicts(
            "The user adopted codebase-memory to index repositories. It is the sole layer now.",
            "Codegraph is the primary tool the user runs to index repositories.",
        )
        is not None
    )


@pytest.mark.xfail(strict=True, reason="lexical rules cannot tell one holder from two")
def test_one_holder_described_twice_does_not_dispute_the_role_with_itself():
    assert (
        supersede.contradicts(
            "User previously worked as the sole backend engineer on a booking product "
            "for ferry operators.",
            "User previously worked as the sole backend engineer on a platform for twenty months.",
        )
        is None
    )


def test_a_shared_subject_without_exclusivity_does_not_contradict():
    assert (
        supersede.contradicts(
            "The user installed codegraph last Tuesday",
            "The user uninstalled codegraph this morning",
        )
        is None
    )


# Stand-ins for three reviewed facts that each matched a dozen unrelated ones.
# Every one mentions a removal, and none of the facts below is what was removed.
PROXY_GONE = (
    "Launching the standalone `globex` CLI from a cron job inherits Globex Desktop "
    "settings that point auth at a proxy that no longer exists, causing a 401."
)
TAG_CONVENTION = (
    "The user follows a convention of marking old helpers with the JSDoc "
    "@deprecated tag for deprecating helpers without runtime warnings."
)
SKILL_GONE = (
    "The user has custom skills including notekeeper. The tablefmt skill was "
    "removed on 2026-03-02 and is no longer installed."
)
TABLEFMT_IN_USE = "The user formats tables with the tablefmt skill."


def test_a_removal_is_about_the_words_beside_it_not_a_name_earlier_in_the_sentence():
    """What no longer exists is the proxy; the vendor is only where the story starts."""
    for bystander in (
        "The user prefers Globex Turbo 4 or Globex Mini 4 over Globex Turbo 3.",
        "User prefers Globex Mini 4 for day-to-day documentation and miscellaneous tasks.",
        "User prefers Globex Turbo 4 for deep reasoning tasks involving math or legal precision.",
    ):
        assert supersede.contradicts(PROXY_GONE, bystander) is None, bystander


def test_a_removal_in_a_relative_clause_still_retires_what_the_clause_describes():
    assert (
        supersede.contradicts(
            "The cron job posts to a staging gateway that no longer exists.",
            "Deploys go through the staging gateway.",
        )
        is not None
    )


ONE_GONE_ONE_KEPT = (
    "The nightly exporter was removed and the weekly archiver was kept.",
    "Removed the nightly exporter and kept the weekly archiver.",
    "The nightly exporter was removed but the weekly archiver stays.",
    "The nightly exporter was retired while the weekly archiver remains in use.",
    "The weekly archiver was kept and the nightly exporter was removed.",
    "Kept the weekly archiver and removed the nightly exporter.",
    "The weekly archiver stays but the nightly exporter was removed.",
    "The nightly exporter was removed and the weekly archiver now runs on Sundays.",
)
ARCHIVER_IN_USE = "The weekly archiver writes to the backup volume."
EXPORTER_IN_USE = "The nightly exporter writes to the backup volume."
WATCHDOG_IN_USE = "The watchdog restarts crashed jobs."


@pytest.mark.parametrize("report", ONE_GONE_ONE_KEPT)
@pytest.mark.xfail(strict=True, reason="a bare conjunction does not end a removal's reach")
def test_a_removal_does_not_reach_what_the_same_sentence_reports_kept(report):
    assert supersede.contradicts(report, ARCHIVER_IN_USE) is None


@pytest.mark.parametrize("report", ONE_GONE_ONE_KEPT)
def test_a_removal_beside_something_kept_still_retires_what_it_names(report):
    assert supersede.contradicts(report, EXPORTER_IN_USE) is not None


def test_two_things_removed_together_are_both_reported_gone():
    for report in (
        "The nightly exporter was removed and the weekly archiver was dropped.",
        "Removed the nightly exporter and the weekly archiver.",
        "Removed the nightly exporter and the watchdog and the weekly archiver.",
    ):
        assert supersede.contradicts(report, ARCHIVER_IN_USE) is not None, report


@pytest.mark.parametrize(
    ("report", "still_asserted"),
    [
        ("Removed the nightly exporter and the watchdog that kept it alive.", WATCHDOG_IN_USE),
        ("Removed the nightly exporter and the watchdog it kept alive.", WATCHDOG_IN_USE),
        ("The nightly exporter kept failing and was removed.", EXPORTER_IN_USE),
        ("The nightly exporter and the logs it kept were removed.", EXPORTER_IN_USE),
        ("The nightly exporter was disabled and remains uninstalled.", EXPORTER_IN_USE),
        ("We kept the nightly exporter for a month but removed it on Friday.", EXPORTER_IN_USE),
        ("The nightly exporter was removed and is no longer kept there.", EXPORTER_IN_USE),
        ("The nightly exporter was removed and the weekly archiver wasn't kept.", ARCHIVER_IN_USE),
    ],
)
def test_a_keep_word_beside_a_removal_does_not_spare_what_is_gone(report, still_asserted):
    assert supersede.contradicts(report, still_asserted) is not None


def test_a_removal_after_something_kept_still_looks_back_one_sentence():
    assert (
        supersede.contradicts(
            "The nightly exporter ran at night. The logs were kept but it was removed.",
            EXPORTER_IN_USE,
        )
        is not None
    )


def test_a_signal_quoted_as_code_names_a_tag_and_reports_nothing_gone():
    for bystander in (
        "Wants a hands-off workflow where routine notes file themselves without manual steps.",
        "User follows YAGNI principles.",
        "User prefers routine notes to be appended without manual review.",
        "The user follows a staged rollout for schema changes, one table per stage.",
        "The user follows the principle of small reversible changes.",
        "User is frustrated with sync tools that overwrite manual edits without checking recency.",
        "The user documents naming conventions for helpers in the README.",
    ):
        assert supersede.contradicts(TAG_CONVENTION, bystander) is None, bystander


def test_a_backticked_signal_is_a_name_too():
    assert (
        supersede.contradicts(
            "Mark old endpoints with `deprecated` in the gateway schema.",
            "The gateway schema lists every endpoint the service exposes.",
        )
        is None
    )


def test_a_plain_deprecation_still_retires_what_it_names():
    assert supersede.contradicts("The tablefmt skill is deprecated.", TABLEFMT_IN_USE) is not None


def test_the_state_a_thing_is_no_longer_in_is_not_the_thing():
    """ "No longer installed" is about one skill, not about everything installed."""
    for bystander in (
        "The user has the acme CLI installed at /Users/alice/bin/acme.",
        "User's pathfinder CLI is installed at ~/.local/bin/pathfinder.",
        "User uses an extension named `quietmode` installed via the marketplace.",
    ):
        assert supersede.contradicts(SKILL_GONE, bystander) is None, bystander


def test_a_removal_stops_at_the_end_of_its_sentence():
    for bystander in (
        "The user reviews notekeeper suggestions every morning.",
        "The user keeps custom shell functions in a dotfiles repo.",
    ):
        assert supersede.contradicts(SKILL_GONE, bystander) is None, bystander


def test_a_removal_in_a_later_sentence_still_retires_what_it_names():
    assert supersede.contradicts(SKILL_GONE, TABLEFMT_IN_USE) is not None


def test_a_removal_retires_what_follows_it_as_well_as_what_precedes_it():
    for report in (
        "The user no longer uses tablefmt for reports.",
        "The user uninstalled the tablefmt skill last week.",
        "The `tablefmt` skill was removed.",
    ):
        assert supersede.contradicts(report, TABLEFMT_IN_USE) is not None, report


def test_what_a_thing_no_longer_is_can_be_the_subject():
    for report, standing in (
        (
            "The user is no longer vegetarian.",
            "The user is a strict vegetarian and cooks at home.",
        ),
        ("There is no longer tablefmt on this machine.", TABLEFMT_IN_USE),
    ):
        assert supersede.contradicts(report, standing) is not None, report


def test_a_removal_reaches_its_subject_across_a_long_modifier():
    for report in (
        "The tablefmt skill the user installed last spring for report formatting was removed.",
        "The user removed the old unused legacy global tablefmt skill.",
        "Tablefmt was the formatter for every weekly report but is gone.",
    ):
        assert supersede.contradicts(report, TABLEFMT_IN_USE) is not None, report


def test_a_removal_said_of_it_reaches_the_sentence_before():
    for report in (
        "The user tried tablefmt. It was removed in March.",
        "The user had a tablefmt skill. It is no longer installed.",
    ):
        assert supersede.contradicts(report, TABLEFMT_IN_USE) is not None, report


def test_an_abbreviation_does_not_end_the_sentence():
    assert (
        supersede.contradicts("Tablefmt by Globex Inc. was removed.", TABLEFMT_IN_USE)
        is not None
    )


def test_a_removal_that_someone_reports_is_still_about_what_they_name():
    """ "that" opens a reported clause here, not a description of the word before it."""
    assert (
        supersede.contradicts("The user reported that tablefmt was removed.", TABLEFMT_IN_USE)
        is not None
    )


GLOBEX_SYNC = "Globex Desktop syncs drafts to the shared drive."
CODEGRAPH_IN_USE = "The user indexes repos with codegraph."


@pytest.mark.parametrize(
    "report",
    [
        "The user tried tablefmt for a month. The user no longer uses it.",
        "The user tried tablefmt for a month. The user removed it in June.",
        "The user tried tablefmt and codegraph. The user uninstalled them.",
    ],
)
def test_a_removal_whose_object_is_a_pronoun_reaches_the_sentence_before(report):
    assert supersede.contradicts(report, TABLEFMT_IN_USE) is not None


@pytest.mark.parametrize(
    "report",
    [
        "The user tried tablefmt. Later it was removed.",
        "The user tried tablefmt. Now it is gone.",
        "The user tried tablefmt and codegraph. They were removed.",
        "The user tried tablefmt and codegraph. They were both removed.",
        "The user tried tablefmt and codegraph. Both were removed.",
        "The user tried tablefmt and codegraph. These were removed.",
        "The user tried tablefmt and codegraph. Those were removed.",
        "The user tried tablefmt. This was removed.",
        "The user tried tablefmt. That was removed.",
    ],
)
def test_a_removal_whose_subject_is_a_pronoun_reaches_the_sentence_before(report):
    assert supersede.contradicts(report, TABLEFMT_IN_USE) is not None


@pytest.mark.parametrize(
    "report",
    [
        "The user writes release notes in Globex Desktop. This morning the user uninstalled acme.",
        "The user writes release notes in Globex Desktop. That same day the acme hub was deleted.",
        "The user writes release notes in Globex Desktop. Both acme plugins were removed.",
    ],
)
def test_a_determiner_is_not_a_pronoun(report):
    assert supersede.contradicts(report, GLOBEX_SYNC) is None


@pytest.mark.parametrize(
    "report",
    [
        "The user writes release notes in Globex Desktop. The user removed acme because it lagged.",
        "The user writes release notes in Globex Desktop. It removed the acme plugin on upgrade.",
        "The user writes release notes in Globex Desktop. The acme plugin was removed from it.",
        "The user writes release notes in Globex Desktop. Acme was removed because it lagged.",
        "The user writes release notes in Globex Desktop. It no longer loads the acme plugin.",
    ],
)
def test_a_pronoun_that_is_not_the_thing_removed_does_not_reach_back(report):
    assert supersede.contradicts(report, GLOBEX_SYNC) is None


def test_a_removal_of_a_noun_the_sentence_before_introduced_reaches_back():
    report = "The laptop had a tablefmt skill. The skill was removed."

    assert supersede.contradicts(report, TABLEFMT_IN_USE) is not None


@pytest.mark.parametrize(
    "report",
    [
        "The team writes release notes in Globex Desktop. The team has removed acme.",
        "The team writes release notes in Globex Desktop. The team no longer uses acme.",
    ],
)
def test_a_noun_repeated_as_the_one_removing_does_not_reach_back(report):
    assert supersede.contradicts(report, GLOBEX_SYNC) is None


def test_a_repeated_noun_reaches_back_for_its_own_phrase_and_no_further():
    report = "The user drafts in Globex Desktop with the acme plugin. The plugin was removed."

    assert supersede.contradicts(report, GLOBEX_SYNC) is None
    assert supersede.contradicts(report, "The acme plugin loads on startup.") is not None


def test_a_title_does_not_end_the_sentence():
    report = "The tablefmt skill written by Dr. Smith was removed."

    assert supersede.contradicts(report, TABLEFMT_IN_USE) is not None


@pytest.mark.parametrize(
    "report",
    [
        "Does the user still write notes in Globex Desktop? Acme was removed.",
        "The user writes release notes in Globex Desktop! Acme was removed.",
        "The user writes release notes in Globex Desktop. `acme` was removed.",
        "The user keeps Globex Desktop (for release notes.) The acme CLI was removed.",
    ],
)
def test_a_sentence_ends_however_it_is_punctuated(report):
    assert supersede.contradicts(report, GLOBEX_SYNC) is None


@pytest.mark.parametrize(
    "gone",
    [
        "a host that no longer exists",
        "a host which no longer exists",
        "a host that was removed",
        "a host which has been removed",
        "a host that was recently removed",
        "a host that has already been deleted",
        "a host that was removed and deleted",
        "a contractor who is no longer available",
    ],
)
def test_a_removal_in_a_relative_clause_is_about_what_the_clause_describes(gone):
    assert supersede.contradicts(f"Globex Desktop posts to {gone}.", GLOBEX_SYNC) is None


def test_a_relative_clause_speaks_for_the_noun_phrase_nearest_to_it():
    report = "Codegraph needs a daemon that no longer exists."

    assert supersede.contradicts(report, CODEGRAPH_IN_USE) is None


def test_a_noun_phrase_keeps_what_qualifies_it():
    report = "The user had the tablefmt skill for formatting weekly status notes that was removed."

    assert supersede.contradicts(report, TABLEFMT_IN_USE) is not None


@pytest.mark.parametrize(
    "report",
    [
        "The user confirmed that removal of codegraph is complete.",
        "The user said that deprecated tool codegraph is off the laptop.",
        "The user wrote a script that removed codegraph.",
        "The user ran an installer that has removed codegraph.",
    ],
)
def test_a_removal_something_else_carried_out_is_about_what_follows_it(report):
    assert supersede.contradicts(report, CODEGRAPH_IN_USE) is not None


@pytest.mark.parametrize(
    "report",
    [
        "The index marks stale rows with `status: removed` in the codegraph schema.",
        "Run the weekly sweep with `--deleted` to list codegraph tombstones.",
    ],
)
def test_a_signal_anywhere_inside_a_code_span_reports_nothing_gone(report):
    assert supersede.contradicts(report, CODEGRAPH_IN_USE) is None


def test_a_name_inside_a_code_span_can_still_be_reported_gone():
    report = "The `codegraph index` job was removed."

    assert supersede.contradicts(report, CODEGRAPH_IN_USE) is not None


@pytest.mark.parametrize(
    "report",
    [
        "The user tried tablefmt. It's no longer installed.",
        "The user tried tablefmt. It's been removed.",
        "The user tried tablefmt and fdfind. They're gone.",
        "The user tried tablefmt and fdfind. All of them were removed.",
        "The user tried tablefmt and fdfind. The user removed both of them.",
    ],
)
def test_a_contracted_or_quantified_pronoun_reaches_the_sentence_before(report):
    assert supersede.contradicts(report, TABLEFMT_IN_USE) is not None


@pytest.mark.parametrize(
    "report",
    [
        "The user runs codegraph, graphify and fdfind. None of them were removed.",
        "The user runs codegraph, graphify and fdfind. Some of them were removed.",
        "The user runs codegraph, graphify and fdfind. One of these was removed.",
    ],
)
def test_a_removal_said_of_part_of_them_retires_none_of_them(report):
    assert supersede.contradicts(report, CODEGRAPH_IN_USE) is None


@pytest.mark.parametrize(
    "report",
    [
        "The user drafts in Globex Desktop, which no longer requires a login.",
        "The user drafts in Globex Desktop, and it is no longer slow.",
        "The user drafts in Globex Desktop, unless it is no longer available.",
        "The user installed the acme plugin for Globex Desktop, but it was removed.",
        "The acme plugin, a bridge to Globex Desktop, was removed.",
        "The user drafts in Globex Desktop with acme plugins, but the plugins were removed.",
    ],
)
def test_a_removal_after_a_comma_does_not_reach_back_into_its_sentence(report):
    assert supersede.contradicts(report, GLOBEX_SYNC) is None


@pytest.mark.xfail(strict=True, reason="a removal after a comma looks back at nothing")
@pytest.mark.parametrize(
    "report",
    [
        "The user tried the tablefmt skill, which was removed in March.",
        "The user tried tablefmt, but it was removed.",
        "The tablefmt skill, once popular, was dropped.",
    ],
)
def test_a_removal_after_a_comma_finds_its_subject_earlier_in_the_sentence(report):
    assert supersede.contradicts(report, TABLEFMT_IN_USE) is not None


def test_a_clause_that_names_what_is_gone_leaves_the_clause_before_alone():
    report = "The user writes release notes in Globex Desktop, and the acme plugin was removed."

    assert supersede.contradicts(report, GLOBEX_SYNC) is None


@pytest.mark.parametrize(
    "report",
    [
        "The user writes release notes in Globex Desktop. Gone is the acme plugin.",
        "The user writes release notes in Globex Desktop. No longer installed: the acme plugin.",
        "The user writes release notes in Globex Desktop. Removed the acme plugin in June.",
    ],
)
def test_a_removal_that_opens_its_sentence_names_what_follows_it(report):
    assert supersede.contradicts(report, GLOBEX_SYNC) is None


def test_a_script_that_removed_something_is_not_itself_gone():
    report = "The user wrote a script that removed codegraph."

    assert supersede.contradicts(report, "The user maintains a backup script.") is None


def test_what_a_thing_no_longer_does_is_about_that_thing_and_what_follows():
    host = "Globex Desktop posts to a host that no longer responds."
    script = "The user wrote a script that no longer uses codegraph."

    assert supersede.contradicts(host, GLOBEX_SYNC) is None
    assert supersede.contradicts(script, CODEGRAPH_IN_USE) is not None


@pytest.mark.parametrize(
    "state",
    [
        "installed",
        "available",
        "present",
        "needed",
        "supported",
        "maintained",
        "active",
        "running",
        "configured",
        "recommended",
        "enabled",
        "required",
    ],
)
def test_each_state_a_thing_is_no_longer_in_is_not_the_thing(state):
    report = f"The acme relay is no longer {state}."
    standing = f"The Globex Desktop relay is {state} on the laptop."

    assert supersede.contradicts(report, standing) is None


def test_how_a_thing_is_no_longer_in_a_state_is_not_the_thing_either():
    report = "The acme relay is no longer actively maintained."
    standing = "The Globex Desktop relay is actively maintained by the vendor."

    assert supersede.contradicts(report, standing) is None


_FIVE_TOOLS = ("tablefmt", "codegraph", "graphify", "ripgrep", "fdfind")


def _five_tool_pool() -> list[Memory]:
    return [
        _promoted(f"The user relies on {tool} daily.", kind=Kind.tooling).model_copy(
            update={"id": f"mem-{i:04d}"}
        )
        for i, tool in enumerate(_FIVE_TOOLS, 1)
    ]


def test_a_class_revocation_retires_every_item_of_a_long_list():
    sweep = _promoted(
        "All of tablefmt codegraph graphify ripgrep and fdfind were removed this morning.",
        kind=Kind.tooling,
    ).model_copy(update={"id": "mem-0099"})

    verdict = supersede.assess(sweep, _five_tool_pool())

    assert not verdict.anomaly
    assert len(verdict.ids) == len(_FIVE_TOOLS)


def test_a_long_list_without_a_quantifier_is_held_whole_and_never_retired_in_part():
    sweep = _promoted(
        "The user uninstalled tablefmt codegraph graphify neovim ripgrep and fdfind.",
        kind=Kind.tooling,
    ).model_copy(update={"id": "mem-0099"})

    verdict = supersede.assess(sweep, _five_tool_pool())

    assert verdict.anomaly
    assert verdict.ids == ()


def _sweep_of_five(fact: str) -> supersede.Verdict:
    sweep = _promoted(fact, kind=Kind.tooling).model_copy(update={"id": "mem-0099"})
    return supersede.assess(sweep, _five_tool_pool())


def test_a_long_list_a_relative_clause_describes_is_held_whole_too():
    verdict = _sweep_of_five(
        "The laptop had tablefmt codegraph graphify ripgrep and fdfind which were removed."
    )

    assert verdict.anomaly
    assert verdict.ids == ()


def test_a_class_revocation_a_relative_clause_describes_retires_every_item():
    verdict = _sweep_of_five(
        "The inventory lists all of tablefmt codegraph graphify ripgrep and fdfind "
        "that were removed."
    )

    assert not verdict.anomaly
    assert len(verdict.ids) == len(_FIVE_TOOLS)


def test_a_quantifier_in_another_sentence_revokes_no_class():
    verdict = _sweep_of_five(
        "The user keeps all dotfiles in git. "
        "The user uninstalled tablefmt codegraph graphify ripgrep and fdfind."
    )

    assert verdict.anomaly
    assert verdict.ids == ()


def test_a_fact_reporting_one_removal_is_not_held_back_as_a_sweep():
    """Each stand-in used to match more than the cap allows, which froze it."""
    pool = [
        _promoted(fact, kind=Kind.tooling)
        for fact in (
            "The user has the acme CLI installed at /Users/alice/bin/acme.",
            "User's pathfinder CLI is installed at ~/.local/bin/pathfinder.",
            "User uses an extension named `quietmode` installed via the marketplace.",
            "The user reviews notekeeper suggestions every morning.",
            "The user keeps custom shell functions in a dotfiles repo.",
            TABLEFMT_IN_USE,
        )
    ]
    pool = [m.model_copy(update={"id": f"mem-{i:04d}"}) for i, m in enumerate(pool, 1)]
    candidate = _promoted(SKILL_GONE, kind=Kind.tooling).model_copy(update={"id": "mem-0099"})

    verdict = supersede.assess(candidate, pool)

    assert not verdict.anomaly
    assert verdict.ids == ("mem-0006",)


# ---------------------------------------------------------------------------
# Effect at capture time
# ---------------------------------------------------------------------------


def test_a_superseded_fact_stops_being_recalled(tmp_path):
    from engram.bridge import review

    store = MarkdownStore(tmp_path)
    old = store.add(_promoted(OLD_PRIMARY, kind=Kind.tooling))
    assert old.id in {m.id for m in rank(store.list(), today=dt.date(2026, 7, 29))}

    new = store.add(Memory(fact=NEW_PRIMARY, kind=Kind.tooling))
    review.approve(store, new.id, confirm=True)

    assert old.id not in {m.id for m in rank(store.list(), today=dt.date(2026, 7, 29))}


def test_a_superseded_fact_is_queued_for_review(tmp_path):
    from engram.bridge import review

    store = MarkdownStore(tmp_path)
    old = store.add(_promoted(OLD_PRIMARY, kind=Kind.tooling))

    new = store.add(Memory(fact=NEW_PRIMARY, kind=Kind.tooling))
    review.approve(store, new.id, confirm=True)

    item = store.queue_get(old.id)
    assert item is not None
    assert new.id in item["reason"]


def test_capture_leaves_uncontradicted_facts_promoted(tmp_path):
    store = MarkdownStore(tmp_path)
    keeper = store.add(_promoted("The user lives in Cyprus", kind=Kind.location))

    remember(store, NEW_PRIMARY, kind=Kind.tooling)

    assert store.get(keeper.id).status == Status.promoted


def test_harvest_proposes_too(tmp_path):
    """The path that produced the real damage must propose, never retire."""
    import json

    from engram.capture.sessions import harvest_session

    class Stub:
        def complete(self, system: str, user: str) -> str:
            return json.dumps(
                {"candidates": [{"fact": NEW_PRIMARY, "kind": "tooling", "confidence": 0.9}]}
            )

    store = MarkdownStore(tmp_path / "store")
    old = store.add(_promoted(OLD_PRIMARY, kind=Kind.tooling))
    fixture = tmp_path / "s.jsonl"
    fixture.write_text(
        json.dumps({"message": {"role": "user", "content": "swapped my code graph tool"}}),
        encoding="utf-8",
    )

    result = harvest_session(store, fixture, harness="claude-code", extractor=Stub())

    assert store.get(old.id).status == Status.promoted
    assert old.id in result["disputed"]


# ---------------------------------------------------------------------------
# Authority: an unreviewed fact proposes, it does not retire
# ---------------------------------------------------------------------------


def test_an_unreviewed_fact_retires_nothing(tmp_path):
    """The whole incident in one test.

    A freshly harvested candidate is not knowledge yet. Letting one retire a
    fact a human approved inverts the trust the rest of engram is built on.
    """
    store = MarkdownStore(tmp_path)
    old = store.add(_promoted("The user's documentation uses em dashes throughout."))
    new = store.add(Memory(fact=DASH_PREFERENCE))

    verdict = supersede.propose(store, new)

    assert verdict.ids == (old.id,)
    assert store.get(old.id).status == Status.promoted
    assert store.queue_get(old.id) is None, "a reviewed fact was written to by a pending one"


def test_the_proposal_rides_the_new_fact(tmp_path):
    """The reviewer decides on the newcomer, so that is where its claim belongs."""
    store = MarkdownStore(tmp_path)
    old = store.add(_promoted("The user's documentation uses em dashes throughout."))
    new = store.add(Memory(fact=DASH_PREFERENCE))

    supersede.propose(store, new)

    envelope = store.queue_get(new.id)
    assert envelope is not None
    assert "would supersede" in envelope["reason"]
    assert old.id in envelope["reason"]


def test_capture_only_proposes(tmp_path):
    store = MarkdownStore(tmp_path)
    old = store.add(_promoted(OLD_PRIMARY, kind=Kind.tooling))

    result = stage(store, NEW_PRIMARY, kind=Kind.tooling)

    assert result.disputed == (old.id,)
    assert store.get(old.id).status == Status.promoted


def test_promotion_is_what_applies_a_supersession(tmp_path):
    from engram.bridge import review

    store = MarkdownStore(tmp_path)
    old = store.add(_promoted(OLD_PRIMARY, kind=Kind.tooling))
    keeper = store.add(_promoted("The user lives in Cyprus", kind=Kind.location))
    new = store.add(Memory(fact=NEW_PRIMARY, kind=Kind.tooling))

    result = review.approve(store, new.id, confirm=True, today=dt.date(2026, 7, 29))

    assert result["superseded"] == (old.id,)
    retired = store.get(old.id)
    assert retired.status == Status.superseded
    assert retired.superseded_by == new.id
    assert retired.superseded_at == dt.date(2026, 7, 29)
    assert store.get(keeper.id).status == Status.promoted


def test_a_supersession_records_why_it_happened(tmp_path):
    from engram.bridge import review

    store = MarkdownStore(tmp_path)
    old = store.add(_promoted(OLD_PRIMARY, kind=Kind.tooling))
    new = store.add(Memory(fact=NEW_PRIMARY, kind=Kind.tooling))

    review.approve(store, new.id, confirm=True)

    assert "codegraph" in store.get(old.id).superseded_reason


def test_a_fact_only_retires_facts_of_a_kind_it_could_be_about(tmp_path):
    """A note about a deleted worktree is not a verdict on how the user works."""
    store = MarkdownStore(tmp_path)
    old = store.add(_promoted("The user prefers worktrees for parallel sessions."))
    new = store.add(
        Memory(
            fact="The user's worktree was deleted mid-session by an external process.",
            kind=Kind.constraint,
            status=Status.promoted,
        )
    )

    assert supersede.apply(store, new).ids == ()
    assert store.get(old.id).status == Status.promoted


# ---------------------------------------------------------------------------
# The cap: one fact retiring many is a bug, not a discovery
# ---------------------------------------------------------------------------

_SWEEP = "The user uninstalled codegraph graphify ripgrep and fdfind this morning."
_SWEPT = (
    "The user's system includes a codegraph.",
    "graphify renders the dependency graph.",
    "The user greps with ripgrep.",
    "fdfind is installed on this machine.",
)


def _sweeper(store: MarkdownStore, fact: str) -> Memory:
    for victim in _SWEPT:
        store.add(_promoted(victim, kind=Kind.tooling))
    return store.add(Memory(fact=fact, kind=Kind.tooling, status=Status.promoted))


def test_a_fact_that_would_retire_the_store_retires_nothing(tmp_path):
    store = MarkdownStore(tmp_path)
    sweeper = _sweeper(store, _SWEEP)

    verdict = supersede.apply(store, sweeper)

    assert verdict.ids == ()
    assert verdict.anomaly
    assert {m.status for m in store.list() if m.id != sweeper.id} == {Status.promoted}


def test_an_explicit_bulk_revocation_may_pass_the_cap(tmp_path):
    """Retiring a whole class is a real thing to say; it just has to be said."""
    store = MarkdownStore(tmp_path)
    sweeper = _sweeper(
        store, "All of codegraph graphify ripgrep and fdfind were removed this morning."
    )

    verdict = supersede.apply(store, sweeper)

    assert len(verdict.ids) == len(_SWEPT)
    assert not verdict.anomaly


def test_an_over_cap_proposal_says_so_in_the_queue(tmp_path):
    store = MarkdownStore(tmp_path)
    for victim in _SWEPT:
        store.add(_promoted(victim, kind=Kind.tooling))
    candidate = store.add(Memory(fact=_SWEEP, kind=Kind.tooling))

    verdict = supersede.propose(store, candidate)

    assert verdict.anomaly
    assert "cap" in store.queue_get(candidate.id)["reason"]


# ---------------------------------------------------------------------------
# Recovering a superseded fact
# ---------------------------------------------------------------------------


def test_restore_puts_a_retired_fact_back_in_recall(tmp_path):
    from engram.bridge import review

    store = MarkdownStore(tmp_path)
    old = store.add(_promoted(OLD_PRIMARY, kind=Kind.tooling))
    new = store.add(Memory(fact=NEW_PRIMARY, kind=Kind.tooling))
    review.approve(store, new.id, confirm=True)

    result = review.restore(store, old.id)

    assert result["ok"], result
    restored = store.get(old.id)
    assert restored.status == Status.promoted
    assert restored.superseded_by is None
    assert restored.superseded_at is None
    assert restored.superseded_reason is None


def test_restore_drops_the_envelope_that_explained_the_retirement(tmp_path):
    """A surviving envelope would keep re-listing a fact that is back in recall."""
    from engram.bridge import review

    store = MarkdownStore(tmp_path)
    old = store.add(_promoted(OLD_PRIMARY, kind=Kind.tooling))
    new = store.add(Memory(fact=NEW_PRIMARY, kind=Kind.tooling))
    review.approve(store, new.id, confirm=True)
    assert store.queue_get(old.id) is not None

    review.restore(store, old.id)

    assert store.queue_get(old.id) is None


def test_restore_by_superseder_undoes_the_whole_sweep(tmp_path):
    from engram.bridge import review

    store = MarkdownStore(tmp_path)
    sweeper = _sweeper(store, "All of codegraph graphify ripgrep and fdfind were removed.")
    retired = supersede.apply(store, sweeper).ids
    assert len(retired) == len(_SWEPT)

    result = review.restore_by(store, sweeper.id)

    assert sorted(result["restored"]) == sorted(retired)
    assert all(store.get(mid).status == Status.promoted for mid in retired)


def test_restore_refuses_a_fact_nothing_retired(tmp_path):
    from engram.bridge import review

    store = MarkdownStore(tmp_path)
    mem = store.add(_promoted("prefers pnpm"))

    result = review.restore(store, mem.id)

    assert not result["ok"]
    assert "not superseded" in result["error"]


def test_a_superseded_fact_can_be_re_verified(tmp_path):
    from engram.bridge import review

    store = MarkdownStore(tmp_path)
    mem = store.add(Memory(fact="prefers pnpm", status=Status.superseded))

    result = review.approve(store, mem.id, confirm=True, today=dt.date(2026, 7, 29))

    assert result["ok"], result
    refreshed = store.get(mem.id)
    assert refreshed.status == Status.promoted
    assert refreshed.last_verified == dt.date(2026, 7, 29)


def test_a_decayed_fact_can_also_be_re_verified(tmp_path):
    """`stale` stays promotable too - both are awaiting the same human call."""
    from engram.bridge import review

    store = MarkdownStore(tmp_path)
    mem = store.add(Memory(fact="prefers pnpm", status=Status.stale))

    assert review.approve(store, mem.id, confirm=True, today=dt.date(2026, 7, 29))["ok"]
    assert store.get(mem.id).status == Status.promoted


# ---------------------------------------------------------------------------
# Confidence decay
# ---------------------------------------------------------------------------


def test_effective_confidence_is_full_when_just_verified():
    mem = Memory(fact="x", confidence=0.9, decay="180d", last_verified=dt.date(2026, 7, 29))
    assert effective_confidence(mem, today=dt.date(2026, 7, 29)) == 0.9


def test_effective_confidence_halves_at_the_midpoint_of_the_horizon():
    mem = Memory(fact="x", confidence=0.8, decay="100d", last_verified=dt.date(2026, 1, 1))
    midpoint = dt.date(2026, 1, 1) + dt.timedelta(days=50)
    assert effective_confidence(mem, today=midpoint) == 0.4


def test_effective_confidence_bottoms_out_at_the_horizon():
    mem = Memory(fact="x", confidence=0.9, decay="10d", last_verified=dt.date(2026, 1, 1))
    assert effective_confidence(mem, today=dt.date(2026, 6, 1)) == 0.0


def test_recall_ranks_a_freshly_verified_fact_above_a_decayed_one(tmp_path):
    old = Memory(
        fact="uses tmux for terminal multiplexing",
        confidence=0.95,
        decay="180d",
        status=Status.promoted,
        last_verified=dt.date(2026, 2, 1),
    )
    fresh = Memory(
        fact="uses zellij for terminal multiplexing",
        confidence=0.7,
        decay="180d",
        status=Status.promoted,
        last_verified=dt.date(2026, 7, 28),
    )

    ranked = rank([old, fresh], today=dt.date(2026, 7, 29))

    assert [m.fact for m in ranked][0] == fresh.fact


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------


def test_doctor_reports_superseded_memories():
    mem = Memory(
        id="mem-0001", fact="uses codegraph as their primary tool", status=Status.superseded
    )
    assert doctor([mem])["superseded"] == ["mem-0001"]


def test_decayed_and_contradicted_are_different_states():
    """Two unrelated ways a fact stops being true; conflating them loses one.

    A fact past its decay horizon has merely gone unconfirmed - time did that,
    and re-verifying it is routine. A superseded fact was actively contradicted
    by newer evidence. Sharing one status would let a sweep that retires the
    forgotten also silently retire the disputed.
    """
    decayed = Memory(
        id="mem-0001",
        fact="uses tmux for terminal multiplexing",
        status=Status.promoted,
        decay="30d",
        last_verified=dt.date(2026, 1, 1),
    )
    contradicted = Memory(id="mem-0002", fact="uses codegraph", status=Status.superseded)

    report = doctor([decayed, contradicted], today=dt.date(2026, 7, 29))

    assert report["stale"] == ["mem-0001"]
    assert report["superseded"] == ["mem-0002"]


def test_a_superseded_fact_is_not_reported_as_merely_decayed():
    contradicted = Memory(id="mem-0002", fact="uses codegraph", status=Status.superseded)
    assert doctor([contradicted])["stale"] == []


def test_doctor_reports_one_fact_that_retired_many():
    """The shape of the incident, read straight off the registry."""
    superseder = Memory(id="mem-0100", fact="dashes were removed", status=Status.promoted)
    swept = [
        Memory(
            id=f"mem-000{n}",
            fact=f"preference {n}",
            status=Status.superseded,
            superseded_by="mem-0100",
        )
        for n in range(1, supersede.MAX_SUPERSEDES + 2)
    ]

    report = doctor([superseder, *swept])

    assert report["mass_supersede"] == [("mem-0100", len(swept))]


def test_doctor_reports_a_retirement_no_reviewed_fact_authorised():
    """Every victim of the incident carries this: retired by a pending fact."""
    unreviewed = Memory(id="mem-0100", fact="dashes were removed", status=Status.pending)
    victim = Memory(
        id="mem-0001", fact="prefers em dashes", status=Status.superseded, superseded_by="mem-0100"
    )

    report = doctor([unreviewed, victim])

    assert report["unauthorized_supersede"] == [("mem-0001", "mem-0100")]


def test_doctor_accepts_a_retirement_a_promoted_fact_authorised():
    superseder = Memory(id="mem-0100", fact="dashes were removed", status=Status.promoted)
    victim = Memory(
        id="mem-0001", fact="prefers em dashes", status=Status.superseded, superseded_by="mem-0100"
    )

    report = doctor([superseder, victim])

    assert report["unauthorized_supersede"] == []
    assert report["mass_supersede"] == []


def test_doctor_does_not_call_two_different_applications_a_conflict():
    """Different subjects, one of them dated. Not two answers to one question."""
    first = Memory(
        id="mem-0001",
        fact="User has a pending application (app #77) with micro1 due 2026-06-23.",
        status=Status.promoted,
    )
    second = Memory(
        id="mem-0002",
        fact="User has a pending application (app #95) with AlphaSights.",
        status=Status.promoted,
    )

    assert doctor([first, second])["conflicts"] == []


def test_the_model_can_retire_a_pair_the_lexical_rules_cleared(tmp_path):
    """"Madrid" and "Barcelona" share only "lives" -- no rule here can see it.

    The judge is the only thing that can, so this is the whole reason it exists.
    """
    store = MarkdownStore(tmp_path)
    old = store.add(
        Memory(fact="The user lives in Madrid", kind=Kind.location, status=Status.promoted)
    )
    new = store.add(
        Memory(fact="The user lives in Barcelona", kind=Kind.location, status=Status.promoted)
    )

    assert supersede.contradicts(new.fact, old.fact) is None  # lexical rules decline

    verdict = supersede.apply(
        store, new, judge=lambda a, b: "a local model reads these as mutually exclusive"
    )
    assert verdict.ids == (old.id,)
    assert store.get(old.id).status == Status.superseded


def test_a_fact_is_contested_whichever_side_would_retire_the_other():
    old = _promoted(OLD_PRIMARY, kind=Kind.tooling)
    new = _promoted(NEW_PRIMARY, kind=Kind.tooling)
    unrelated = _promoted("prefers pnpm", kind=Kind.tooling)
    old.id, new.id, unrelated.id = "mem-1", "mem-2", "mem-3"

    assert supersede.contested(old, [new, unrelated])
    assert supersede.contested(new, [old, unrelated])
    assert not supersede.contested(unrelated, [old, new])

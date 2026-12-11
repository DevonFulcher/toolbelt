"""``slack`` in toolbelt's config file: where PRs are posted for review.

``$XDG_CONFIG_HOME/toolbelt/config.yaml`` (see ``toolbelt.git.repo_pull.
default_config_path``)::

    slack:
      channel: C0A0TFP0XC6        # Slack channel ID posts go to; omit to turn Slack off
      name: team-reviews          # optional: the channel's name, shown beside its ID
      bump_after_hours: 24        # hours a post waits for a look before a bump, weekends not counted
      reviewers:                  # who may be asked: Slack display name and user ID
        - {name: will.james, id: U08129C20GZ}
        - {name: patrick.yost, id: U06GXCV7REV}
      assign:                     # who to ask for a PR: the first rule that matches
        - {repo: acme/tooling, to: patrick.yost}
        - {min_lines: 500, to: will.james}            # +added and -deleted lines
        - {max_lines: 150, rotate: [patrick.yost, will.james]}   # asked longest ago
      default: will.james         # when no rule matches
      repos:                      # a repo with its own channel and reviewers
        - repo: acme/platform     # owner/name or just the name
          channel: C0CHXJGM82F
          name: team-platform     # optional, as above
          reviewers:
            - {name: will.james, id: U08129C20GZ}
          assign: []              # as above; optional (without rules, whoever was asked longest ago)
          default: will.james     # optional
      channels:                   # further channels a PR can be moved to; no repo posts there by default
        - channel: C0A0TFP0XC6
          name: team-reviews
          reviewers:
            - {name: will.james, id: U08129C20GZ}

A PR of a repo listed under ``repos`` is posted to that repo's ``channel`` and
asks only its ``reviewers``; the top-level ``channel``, ``reviewers``, ``assign``
and ``default`` apply to every other repo, and ``bump_after_hours`` and
``workspace`` to all.

The channels listed (the top-level one, each of ``repos`` and each of ``channels``) are the ones a PR
can be posted to: the publish dialog lets the user move a PR to any of them, and
then asks that channel's ``reviewers``. A PR can also go as a direct message to the
reviewer asked about it (anyone in any ``reviewers`` list). Two entries with the same ``channel``
share it: the first one's reviewers are offered.

Without ``channel`` toolbelt never reads or posts to Slack and a task's next
action ignores it. A direct message works as the channel (its ID, ``D...``),
which is how to try it out. A bump asks someone other than who was asked
before, from ``reviewers``.
"""

from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path

lazy import yaml

from toolbelt.ui.slack_compose import Person
from toolbelt.ui.slack_posts import DEFAULT_BUMP_AFTER


@dataclass(frozen=True)
class AssignRule:
    """Who to ask for a PR that matches: ``to`` a person, or ``rotate`` among
    several (whoever was asked longest ago). ``repo`` is ``owner/name`` or just
    the name; ``min_lines`` / ``max_lines`` bound the PR's added plus deleted
    lines (``max_lines`` is exclusive)."""

    to: str | None = None
    rotate: tuple[str, ...] = ()
    repo: str | None = None
    min_lines: int | None = None
    max_lines: int | None = None


@dataclass(frozen=True)
class SlackConfig:
    channel: str
    bump_after: timedelta = DEFAULT_BUMP_AFTER
    reviewers: tuple[Person, ...] = ()
    rules: tuple[AssignRule, ...] = field(default_factory=tuple)
    default: str | None = None
    workspace: str | None = None
    repos: tuple[tuple[str, SlackConfig], ...] = ()
    #: Further channels a PR can be moved to, which no repo posts to by default.
    extra: tuple[SlackConfig, ...] = ()
    #: The channel's name, shown beside its ID (``None``: only the ID).
    name: str | None = None

    def for_repo(self, repo: str) -> SlackConfig:
        """The settings for a PR of ``repo`` (``owner/name``): the entry of
        ``repos`` that names it (``owner/name`` or just the name), else this."""
        for name, config in self.repos:
            if name.lower() in (repo.lower(), repo.lower().split("/")[-1]):
                return config
        return self

    def channels(self) -> tuple[SlackConfig, ...]:
        """The settings of each distinct channel a PR can be posted to: the
        top-level one first, then those of ``repos`` and ``channels`` (the
        first entry of a channel listed twice)."""
        found: dict[str, SlackConfig] = {}
        for config in (self, *(config for _, config in self.repos), *self.extra):
            found.setdefault(config.channel, config)
        return tuple(found.values())

    def all_reviewers(self) -> tuple[Person, ...]:
        """Everyone who may be asked, in any channel (by Slack user ID, the first
        entry's name): who a direct message can go to."""
        found: dict[str, Person] = {}
        for config in (self, *(config for _, config in self.repos), *self.extra):
            for person in config.reviewers:
                found.setdefault(person.id, person)
        return tuple(found.values())

    def for_channel(self, channel: str, repo: str) -> SlackConfig:
        """The settings for a PR of ``repo`` posted in ``channel``: those of
        ``repo`` when it posts there anyway, else the first entry for the
        channel. ``channel`` must be one of ``channels()``."""
        own = self.for_repo(repo)
        if own.channel == channel:
            return own
        return next(config for config in self.channels() if config.channel == channel)

    def permalink(self, channel: str, ts: str) -> str | None:
        """The link to the message at ``ts`` in ``channel`` (``None`` without a
        ``workspace``)."""
        if not self.workspace:
            return None
        return f"https://{self.workspace}.slack.com/archives/{channel}/p{ts.replace('.', '')}"


def slack_config(config_file: Path) -> SlackConfig | None:
    """The ``slack`` section, or ``None`` when Slack is not configured."""
    if not config_file.exists():
        return None
    section = (yaml.safe_load(config_file.read_text()) or {}).get("slack") or {}
    channel = section.get("channel")
    if not channel:
        return None
    hours = section.get("bump_after_hours")
    bump_after = timedelta(hours=float(hours)) if hours else DEFAULT_BUMP_AFTER

    def build(entry: dict, channel: str) -> SlackConfig:
        return SlackConfig(
            channel=channel,
            bump_after=bump_after,
            reviewers=tuple(
                Person(name=str(r["name"]), id=str(r["id"]))
                for r in entry.get("reviewers") or []
            ),
            rules=tuple(
                AssignRule(
                    to=rule.get("to"),
                    rotate=tuple(rule.get("rotate") or ()),
                    repo=rule.get("repo"),
                    min_lines=rule.get("min_lines"),
                    max_lines=rule.get("max_lines"),
                )
                for rule in entry.get("assign") or []
            ),
            default=entry.get("default"),
            workspace=section.get("workspace"),
            name=str(entry["name"]) if entry.get("name") else None,
        )

    return replace(
        build(section, str(channel)),
        repos=tuple(
            (str(entry["repo"]), build(entry, str(entry["channel"])))
            for entry in section.get("repos") or []
        ),
        extra=tuple(
            build(entry, str(entry["channel"]))
            for entry in section.get("channels") or []
        ),
    )

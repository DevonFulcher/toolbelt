"""``merge_without_review`` in toolbelt's config file: repos with a no-review
policy, whose PRs the Merge button may merge without a review.

``$XDG_CONFIG_HOME/toolbelt/config.yaml`` (see ``toolbelt.git.repo_pull.
default_config_path``)::

    merge_without_review:
      - dbt-labs/ai-platform    # owner/name or just the name, any case

The PR's next action is unchanged (it still reads Post in Slack, Request review,
...); the card also offers Merge (``LoadedStatus.can_merge_without_review``).
"""

from pathlib import Path

lazy import yaml


def merge_without_review_repos(config_file: Path) -> tuple[str, ...]:
    """The repos listed under ``merge_without_review`` (none when the key or the
    file is missing)."""
    if not config_file.exists():
        return ()
    listed = (yaml.safe_load(config_file.read_text()) or {}).get("merge_without_review")
    return tuple(str(repo) for repo in listed or ())


def allows_merge_without_review(repos: tuple[str, ...], slug: str | None) -> bool:
    """Whether ``slug`` (``owner/name``) is one of ``repos`` (``owner/name`` or
    just the name, case-insensitive, as ``SlackConfig.for_repo`` matches)."""
    if slug is None:
        return False
    return any(
        repo.lower() in (slug.lower(), slug.lower().split("/")[-1]) for repo in repos
    )

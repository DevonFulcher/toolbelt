import { viewedPercent } from "../logic/reviewViewed";

/** How much of a diff is viewed: the lines still to view (`+added -deleted left`), a progress bar and the percent. The Review view's top bar and the branch cards show it. */
export function ReviewProgressBar({
  added,
  deleted,
  totalLines,
  remainingLines,
}: {
  added: number;
  deleted: number;
  totalLines: number;
  remainingLines: number;
}) {
  return (
    <>
      <span className="review-remaining" title="Lines of the files not yet acknowledged">
        <span className="review-added">{`+${added}`}</span> <span className="review-deleted">{`-${deleted}`}</span> left
      </span>
      <progress
        className="review-progress"
        aria-label="Share of changed lines acknowledged"
        max={totalLines || 1}
        value={totalLines - remainingLines}
      />
      <span className="review-percent" title="Share of changed lines acknowledged">
        {`${viewedPercent(totalLines, remainingLines)}%`}
      </span>
    </>
  );
}

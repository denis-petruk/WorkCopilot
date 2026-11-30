import type { RunSnapshot } from "../contracts";
import { ScreenFrame } from "../ui/ScreenFrame";

export interface RetryingProps {
  snapshot: RunSnapshot;
  onCancel(): void;
}

export function Retrying({ snapshot, onCancel }: RetryingProps) {
  return (
    <ScreenFrame
      coordinate="03 / RETRYING"
      title="Retrying the form"
      meta={<span aria-live="polite">{`Pass ${Math.min(3, snapshot.retry_attempt)} of 3`}</span>}
      actions={
        <button type="button" data-action="cancel" onClick={onCancel}>
          Cancel
        </button>
      }
    >
      <p className="faint">
        Blank answers are left for you; walls such as CAPTCHA or sign-in abort the run.
      </p>
    </ScreenFrame>
  );
}

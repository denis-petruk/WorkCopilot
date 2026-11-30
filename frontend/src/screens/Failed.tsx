import { ScreenFrame } from "../ui/ScreenFrame";

export interface FailedProps {
  message: string;
  onStartAnother(): void;
}

export function Failed({ message, onStartAnother }: FailedProps) {
  return (
    <ScreenFrame
      coordinate="12 / FAILED"
      title="Run failed"
      actions={
        <button type="button" className="primary" data-action="another" onClick={onStartAnother}>
          Start a new run
        </button>
      }
    >
      <div className="banner" role="alert">
        {message || "The run stopped before finishing."}
      </div>
    </ScreenFrame>
  );
}

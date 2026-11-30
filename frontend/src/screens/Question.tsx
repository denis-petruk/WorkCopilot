import { useEffect, useState } from "react";
import type { FieldPromptView, RunAnswer } from "../contracts";
import { ScreenFrame } from "../ui/ScreenFrame";

const HARD_PII = new Set([
  "ssn",
  "sin",
  "dob",
  "date_of_birth",
  "passport",
  "government_id",
  "criminal",
  "criminal_history",
  "criminal_record",
  "credit",
  "drug",
  "clearance",
]);

export function questionProgress(index: number, total: number): string {
  const safeTotal = Math.max(total, 1);
  return `${Math.min(Math.max(index, 1), safeTotal)} of ${safeTotal}`;
}

export interface QuestionProps {
  prompt: FieldPromptView;
  error?: string;
  onAnswer(value: RunAnswer): void;
}

export function Question({ prompt, error = "", onAnswer }: QuestionProps) {
  const [value, setValue] = useState<string>("");

  useEffect(() => {
    setValue("");
  }, [prompt.key, prompt.label, prompt.prompt_index]);

  const hard = HARD_PII.has(prompt.key.toLowerCase());
  const helpId = "question-help";
  const index = prompt.prompt_index || 1;
  const total = prompt.prompt_total || 1;

  const inputType =
    prompt.field_type === "number"
      ? "number"
      : prompt.field_type === "email"
        ? "email"
        : "text";

  return (
    <ScreenFrame
      coordinate="07 / QUESTION"
      title="One question"
      meta={questionProgress(index, total)}
      actions={
        <>
          <button
            type="button"
            className="primary"
            data-action="submit"
            disabled={hard}
            onClick={() => {
              if (hard) return;
              onAnswer({ value });
            }}
          >
            Submit answer
          </button>
          <button type="button" data-action="skip" onClick={() => onAnswer("skip")}>
            Skip
          </button>
        </>
      }
    >
      {error ? (
        <div role="alert" className="banner">
          {error}
        </div>
      ) : null}

      <div className="stack">
        <label htmlFor="question-input">{prompt.label}</label>
        {prompt.field_type === "select" && prompt.options.length > 0 ? (
          <select
            id="question-input"
            aria-describedby={helpId}
            disabled={hard}
            value={value}
            onChange={(event) => setValue(event.target.value)}
          >
            <option value="">Choose one</option>
            {prompt.options.map((option) => (
              <option key={option} value={option}>
                {option}
              </option>
            ))}
          </select>
        ) : (
          <input
            id="question-input"
            type={inputType}
            aria-describedby={helpId}
            readOnly={hard}
            value={value}
            onChange={(event) => setValue(event.target.value)}
          />
        )}
        <p id={helpId} className="faint">
          {hard
            ? "This is hard PII. The app cannot answer it; complete it in the browser."
            : "Your answer is stored with the candidate profile."}
        </p>
      </div>
    </ScreenFrame>
  );
}

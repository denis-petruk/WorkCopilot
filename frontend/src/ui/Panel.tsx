import type { ReactNode } from "react";

export interface PanelProps {
  title: string;
  note?: string;
  children: ReactNode;
}

/** A titled block inside a screen; the only place a block `h2` is rendered. */
export function Panel({ title, note, children }: PanelProps) {
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>{title}</h2>
        {note ? <span className="panel-note">{note}</span> : null}
      </div>
      {children}
    </section>
  );
}

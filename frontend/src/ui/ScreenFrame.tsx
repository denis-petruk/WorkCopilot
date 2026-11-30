import type { ReactNode } from "react";

export interface ScreenFrameProps {
  coordinate: string;
  title: string;
  meta?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
}

/**
 * The only component that renders an `h1`. Screens supply their verbatim
 * title and their `NN / NAME` coordinate and keep their own content below.
 */
export function ScreenFrame({ coordinate, title, meta, actions, children }: ScreenFrameProps) {
  const hasMeta = meta !== undefined && meta !== null;
  const hasActions = actions !== undefined && actions !== null;
  return (
    <section className="screen-frame">
      <div className="screen-head">
        <div className="screen-title-block">
          <span className="screen-coordinate">{coordinate}</span>
          <h1>{title}</h1>
          {hasMeta ? <div className="screen-meta">{meta}</div> : null}
        </div>
        {hasActions ? <div className="screen-actions">{actions}</div> : null}
      </div>
      {children}
    </section>
  );
}

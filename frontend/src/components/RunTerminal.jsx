import { useEffect, useRef } from 'react';

export default function RunTerminal({ running, backendRunning, runOrder, runStep, runElapsed, log, wide, onToggleWide, onClear }) {
  const active = running || backendRunning;
  const stages = runOrder.length || 1;
  const endRef = useRef(null);

  useEffect(() => {
    endRef.current?.scrollIntoView({ block: 'end' });
  }, [log.length]);

  return (
    <div className="term">
      <div className="term-head">
        <span className={`term-status ${active ? 'live' : ''}`}/>
        <b>{active ? 'Running' : 'Terminal'}</b>
        {active && <span className="term-timer">{runElapsed.toFixed(1)}s</span>}
        <span className="term-spacer"/>
        <button className="term-btn" onClick={onClear} disabled={active || log.length === 0} title="Clear terminal">Clear</button>
        <button className="term-btn" onClick={onToggleWide} title={wide ? 'Narrow panel' : 'Widen panel'}>
          {wide ? '⇥' : '⇤'}
        </button>
      </div>
      {active && (
        <div className="run-stages term-stages">
          {Array.from({ length: stages }).map((_, i) => (
            <div key={i} className={`run-stage ${i < runStep ? 'done' : i === runStep && running ? 'active' : ''}`}/>
          ))}
        </div>
      )}
      <div className="run-log term-log">
        {log.length === 0 ? (
          <div className="run-log-empty">Terminal ready. Run the workflow to see live output from each agent.</div>
        ) : log.map((l, i) => (
          <div key={i} className={`term-entry ${l.kind || ''}`}>
            <div className="term-meta">
              <span className="who">{l.who}</span>
              <span className="ts">{l.t}</span>
            </div>
            <div className={`term-msg ${['ok', 'err', 'warn'].includes(l.kind) ? l.kind : ''}`}>{l.msg}</div>
            {l.detail && (
              <details className="term-detail">
                <summary>details</summary>
                <pre>{l.detail}</pre>
              </details>
            )}
          </div>
        ))}
        <div ref={endRef}/>
      </div>
    </div>
  );
}

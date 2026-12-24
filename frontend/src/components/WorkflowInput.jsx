import { useState } from 'react';

export default function WorkflowInput({ value, onChange, disabled }) {
  const [open, setOpen] = useState(false);
  const preview = value.trim() ? value.trim().split('\n')[0] : 'Add workflow input';

  if (!open) {
    return (
      <button className="wf-input-pill" onClick={() => setOpen(true)} title="Edit workflow input">
        <span className="wf-input-dot"/>
        <span className="wf-input-label">Input</span>
        <span className={`wf-input-preview ${value.trim() ? '' : 'empty'}`}>{preview}</span>
      </button>
    );
  }

  return (
    <div className="wf-input-card">
      <div className="wf-input-head">
        <b>Workflow input</b>
        <button className="wf-input-close" onClick={() => setOpen(false)} title="Collapse">Done</button>
      </div>
      <textarea
        className="run-input"
        placeholder="Text or task for the first agent in your workflow…"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        disabled={disabled}
        autoFocus
        rows={4}
      />
    </div>
  );
}

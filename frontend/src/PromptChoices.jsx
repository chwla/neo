/** The list a "/" opens over the message box. The box keeps the cursor and handles the keys. */
export default function PromptChoices({ id, prompts, at, onAt, onPick, onOpen }) {
  return (
    <div className="prompt-choices" id={id} role="listbox" aria-label="Saved prompts">
      {prompts.map((one, index) => (
        <button type="button" role="option" id={`${id}-${index}`} key={one.id} tabIndex={-1}
          aria-selected={index === at} className={`prompt-choice${index === at ? " is-at" : ""}`}
          onMouseMove={() => (index === at ? null : onAt?.(index))}
          onMouseDown={(event) => event.preventDefault()} onClick={() => onPick(one)}>
          <strong>{one.name}</strong>
          <span>{one.text.replace(/\s+/g, " ").slice(0, 140)}</span>
        </button>
      ))}
      {prompts.length ? null : (
        <button type="button" className="prompt-choice" tabIndex={-1}
          onMouseDown={(event) => event.preventDefault()} onClick={onOpen}>
          <strong>No saved prompts yet</strong>
          <span>Write one, and a / brings it up here.</span>
        </button>
      )}
    </div>
  );
}

/* Enhance the normal Django radio groups without changing the saved fields. */
(() => {
  const editor = document.querySelector('[data-question-editor]');
  if (!editor) return;
  const dialog = editor.querySelector('dialog');
  if (!dialog.showModal) return;

  const list = editor.querySelector('[data-question-list]');
  const rows = [...list.querySelectorAll('[data-gate-row]')];
  const alternatives = dialog.querySelector('[data-alternatives]');
  const template = editor.querySelector('[data-alternative]');
  const skip = row => row.querySelector('[data-skip] input');
  const selected = row => !skip(row).checked;

  // New members, incomplete submissions and errors need the full catalogue.
  function refresh() {
    const count = rows.filter(selected).length;
    const complete = count === 3 && !editor.querySelector('[data-question-error]');
    editor.querySelector('[data-question-help]').hidden = complete;
    editor.querySelector('[data-question-count]').textContent = count + '/3';
    rows.forEach(row => {
      row.hidden = complete && !selected(row);
      row.querySelector('[data-skip]').hidden = complete;
      // Don't let keyboard navigation select the hidden Skip radio.
      skip(row).disabled = complete && selected(row);
      row.querySelector('[data-replace]').hidden = !complete || rows.length === count;
    });
  }

  function replace(current, next, answer) {
    // Cancel and Escape leave both answers untouched. Only a deliberate
    // Yes or No changes the form, and the member still needs to save.
    dialog.close();
    skip(current).checked = true;
    const radio = next.querySelector('input[value="' + answer + '"]');
    radio.checked = true;
    // Swap positions so a round trip restores the original FormData order
    // used by the shared unsaved-changes check.
    const position = document.createComment('');
    next.replaceWith(position);
    current.replaceWith(next);
    position.replaceWith(current);
    radio.dispatchEvent(new Event('change', { bubbles: true }));
    radio.focus();
  }

  list.addEventListener('change', refresh);
  list.addEventListener('click', event => {
    const button = event.target.closest('[data-replace]');
    if (!button) return;
    const current = button.closest('[data-gate-row]');
    alternatives.replaceChildren();
    rows.filter(row => !selected(row)).forEach(row => {
      const choice = template.content.cloneNode(true);
      choice.querySelector('legend').textContent = row.querySelector('legend').textContent;
      choice.querySelectorAll('button').forEach(answer => {
        answer.addEventListener('click', () => replace(current, row, answer.value));
      });
      alternatives.append(choice);
    });
    dialog.showModal();
    alternatives.scrollTop = 0;
  });
  dialog.querySelector('[data-cancel]').addEventListener('click', () => dialog.close());
  refresh();
})();

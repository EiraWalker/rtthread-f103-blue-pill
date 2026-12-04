export type Field = {
  name: string; label: string; password?: boolean; checkbox?: boolean; value?: string;
  optional?: boolean; maxLength?: number; options?: (string | { value: string; label: string })[];
};
export type Fields = Readonly<Record<string, string>>;
const dialog = document.querySelector<HTMLDialogElement>('#modal')!;
const form = document.querySelector<HTMLFormElement>('#modal-form')!;
const title = document.querySelector<HTMLElement>('#modal-title')!;
const body = document.querySelector<HTMLElement>('#modal-body')!;
const cancel = document.querySelector<HTMLButtonElement>('#modal-cancel')!;
const submit = document.querySelector<HTMLButtonElement>('#modal-submit')!;
let active = false;

export function ask<T>(heading: string, fields: Field[], action: (data: Fields) => T,
                       note = '', label = 'Confirm', configure?: (controls: HTMLFormControlsCollection) => void,
                       signal?: AbortSignal): Promise<Awaited<T> | undefined> {
  if (active || signal?.aborted) return Promise.resolve(undefined);
  active = true;
  title.textContent = heading;
  submit.textContent = label;
  submit.hidden = false;
  cancel.textContent = 'Cancel';
  if (note) { const p = document.createElement('div'); p.textContent = note; body.append(p); }
  for (const field of fields) {
    const wrapper = document.createElement('label');
    wrapper.textContent = field.label;
    let control: HTMLInputElement | HTMLSelectElement;
    if (field.options) {
      control = document.createElement('select');
      for (const option of field.options) {
        control.add(typeof option === 'string' ? new Option(option, option) : new Option(option.label, option.value));
      }
    } else {
      control = document.createElement('input');
      control.type = field.checkbox ? 'checkbox' : field.password ? 'password' : 'text';
      control.autocomplete = 'off';
      control.spellcheck = false;
      control.setAttribute('autocapitalize', 'none');
      control.maxLength = field.maxLength ?? (field.password ? 256 : 80);
    }
    control.name = field.name;
    control.required = !field.optional;
    if (field.value !== undefined) control.value = field.value;
    if (field.checkbox) wrapper.prepend(control);
    else wrapper.append(control);
    body.append(wrapper);
  }
  configure?.(form.elements);
  return new Promise((resolve, reject) => {
    const close = () => dialog.close();
    const closed = () => {
      // A previous dialog's queued close event can arrive after a new one opens.
      if (dialog.open) return;
      cleanup();
      resolve(undefined);
    };
    const cleanup = () => {
      form.onsubmit = null;
      signal?.removeEventListener('abort', abort);
      cancel.removeEventListener('click', close);
      dialog.removeEventListener('close', closed);
      for (const input of body.querySelectorAll('input')) input.value = '';
      body.replaceChildren();
      active = false;
    };
    const abort = () => { close(); closed(); };
    form.onsubmit = (event) => {
      event.preventDefault();
      const data = Object.fromEntries(new FormData(form)) as Record<string, string>;
      cleanup();
      dialog.close();
      // Invoke without yielding: this submit is also a Web Serial user gesture.
      try { resolve(Promise.resolve(action(data))); } catch (error) { reject(error); }
      finally { for (const key of Object.keys(data)) data[key] = ''; }
    };
    cancel.addEventListener('click', close);
    dialog.addEventListener('close', closed);
    dialog.showModal();
    if (signal?.aborted) abort();
    else signal?.addEventListener('abort', abort, { once: true });
  });
}

export function reveal(value: string, kind: 'psk' | 'profile' = 'psk'): Promise<void> {
  if (active) return Promise.resolve();
  active = true;
  title.textContent = kind === 'profile' ? 'Export Profile (temporary)' : 'Export PSK (temporary)';
  submit.hidden = true;
  cancel.textContent = 'Hide';
  const text = document.createElement('input');
  text.type = 'password'; text.readOnly = true; text.value = value;
  text.setAttribute('aria-label', kind === 'profile' ? 'Exported Profile JSON' : 'Exported PSK');
  const show = document.createElement('button');
  show.type = 'button'; show.textContent = 'Reveal for copying';
  show.onclick = () => { text.type = 'text'; text.select(); show.disabled = true; };
  body.append(text, show);
  return new Promise((resolve) => {
    const close = () => dialog.close();
    const timeout = setTimeout(close, 30_000);
    const hideOnBlur = () => { if (document.hidden) close(); };
    cancel.addEventListener('click', close);
    document.addEventListener('visibilitychange', hideOnBlur);
    const closed = () => {
      if (dialog.open) return;
      clearTimeout(timeout);
      dialog.removeEventListener('close', closed);
      document.removeEventListener('visibilitychange', hideOnBlur);
      cancel.removeEventListener('click', close);
      text.value = ''; body.replaceChildren(); active = false;
      resolve();
    };
    dialog.addEventListener('close', closed);
    form.onsubmit = (event) => event.preventDefault();
    dialog.showModal();
  });
}

import type { CredentialMetadata } from './credentials';
import { ask, type Field, type Fields } from './dialogs';
import { canonicalManufacturerData, ManufacturerDataFieldError, type ManufacturerData } from './transport/manufacturer-data';

export const BLE_USAGE = 'connect ble [--manufacturer-filter enable|disable]';

export function manufacturerOverride(args: string[]): boolean | undefined {
  if (!args.length) return undefined;
  if (args.length !== 2 || args[0] !== '--manufacturer-filter' || (args[1] !== 'enable' && args[1] !== 'disable')) {
    throw new Error(`Usage: ${BLE_USAGE}`);
  }
  return args[1] === 'enable';
}

function filterFromInput(company: string, prefix: string, mask: string): ManufacturerData {
  const identifier = company.trim();
  return canonicalManufacturerData({
    companyIdentifier: /^(?:[0-9]+|0x[0-9a-f]+)$/i.test(identifier) ? Number(identifier) : NaN,
    dataPrefix: prefix.trim() || undefined,
    mask: mask.trim() || undefined,
  });
}

const filterFields: Field[] = [
  { name: 'filter', label: 'Manufacturer Data Filter', checkbox: true, optional: true },
  { name: 'company', label: 'Company Identifier (decimal or 0x hex)' },
  { name: 'prefix', label: 'Data Prefix (hex, optional)', optional: true, maxLength: 65536 },
  { name: 'mask', label: 'Mask (hex, optional)', optional: true, maxLength: 65536 },
];

function submittedFilter(data: Fields) {
  return data.filter ? filterFromInput(data.company ?? '', data.prefix ?? '', data.mask ?? '') : undefined;
}

function filterControls(controls: HTMLFormControlsCollection) {
  const toggle = controls.namedItem('filter') as HTMLInputElement;
  const company = controls.namedItem('company') as HTMLInputElement;
  const prefix = controls.namedItem('prefix') as HTMLInputElement;
  const mask = controls.namedItem('mask') as HTMLInputElement;
  const inputs = { companyIdentifier: company, dataPrefix: prefix, mask };

  const validate = () => {
    for (const input of Object.values(inputs)) {
      input.disabled = !toggle.checked;
      input.parentElement!.hidden = !toggle.checked;
      input.setCustomValidity('');
    }
    if (!toggle.checked) return;
    try { filterFromInput(company.value, prefix.value, mask.value); }
    catch (error) {
      if (!(error instanceof ManufacturerDataFieldError)) throw error;
      inputs[error.field].setCustomValidity(error.message);
    }
  };
  toggle.onchange = validate;
  company.oninput = prefix.oninput = mask.oninput = validate;
  return (value?: ManufacturerData, enabled = value !== undefined) => {
    toggle.checked = enabled;
    company.value = value === undefined ? '' : String(value.companyIdentifier);
    prefix.value = value?.dataPrefix ?? '';
    mask.value = value?.mask ?? '';
    validate();
  };
}

export function askBleProfile<T, Profile extends CredentialMetadata>(profiles: Profile[], mode: 'connect' | 'edit',
                                action: (profile: Profile, filter?: ManufacturerData) => T,
                                override?: boolean) {
  const byName = new Map(profiles.map((profile) => [profile.name, profile]));
  const connecting = mode === 'connect';
  return ask(connecting ? 'Connect BLE' : 'Profile Manufacturer Data Filter', [
    { name: 'profile', label: 'Profile', options: profiles.map(({ name }) => name) }, ...filterFields,
  ], (data) => {
    const profile = byName.get(data.profile!);
    if (!profile) throw new Error('Select a Profile.');
    return action(profile, submittedFilter(data));
  }, connecting ? '' : 'Applies to this Profile. Uncheck to remove the saved filter.', connecting ? 'Choose device' : 'Save', (controls) => {
    const profile = controls.namedItem('profile') as HTMLSelectElement;
    const apply = filterControls(controls);
    const applyProfile = () => apply(byName.get(profile.value)?.manufacturerData, override);
    profile.onchange = applyProfile;
    applyProfile();
  });
}

export function askNewBleProfile<T>(fields: Field[], observed: ManufacturerData | undefined, note: string,
                                    action: (data: Fields, filter?: ManufacturerData) => T, signal: AbortSignal) {
  return ask('Save BLE Profile', [...fields, ...filterFields], (data) => action(data, submittedFilter(data)),
    note, 'Save Profile', (controls) => filterControls(controls)(observed), signal);
}

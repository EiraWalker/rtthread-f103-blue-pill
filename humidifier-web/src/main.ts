import { Capacitor } from '@capacitor/core';

interface EnvRow {
  label: string;
  value: string;
}

const webBluetooth =
  typeof navigator !== 'undefined' && 'bluetooth' in navigator ? '可用' : '不可用';

const rows: EnvRow[] = [
  { label: '运行平台', value: Capacitor.getPlatform() },
  { label: '原生容器', value: Capacitor.isNativePlatform() ? '是' : '否' },
  { label: 'Web Bluetooth', value: webBluetooth },
  { label: '构建时间', value: new Date().toISOString() },
];

const list = document.querySelector<HTMLUListElement>('#env');
if (list) {
  for (const { label, value } of rows) {
    const item = document.createElement('li');
    const key = document.createElement('span');
    key.textContent = label;
    const val = document.createElement('span');
    val.textContent = value;
    item.append(key, val);
    list.append(item);
  }
}

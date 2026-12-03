import type { CapacitorConfig } from '@capacitor/cli';

const config: CapacitorConfig = {
  appId: 'com.eirawalker.shell',
  appName: 'shell-client',
  webDir: 'dist',
  android: {
    allowMixedContent: false,
    backgroundColor: '#0c0c0c',
  },
  plugins: {
    SystemBars: { style: 'DARK' },
  },
};

export default config;

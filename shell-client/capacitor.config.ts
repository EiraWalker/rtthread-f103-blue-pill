import type { CapacitorConfig } from '@capacitor/cli';

const config: CapacitorConfig = {
  appId: 'com.eirawalker.shell',
  appName: 'shell-client',
  webDir: 'dist',
  android: {
    allowMixedContent: false,
    backgroundColor: '#0c0c0c',
    loggingBehavior: 'none', // Bridge call arguments can include USB serial key bytes.
  },
  plugins: {
    SystemBars: { style: 'DARK' },
  },
};

export default config;

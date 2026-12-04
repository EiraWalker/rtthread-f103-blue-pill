import type { CapacitorConfig } from '@capacitor/cli';

const config: CapacitorConfig = {
  appId: 'com.eirawalker.shell',
  appName: 'shell-client',
  webDir: 'dist',
  android: {
    allowMixedContent: false,
    backgroundColor: '#0c0c0c',
    loggingBehavior: 'none', // Bridge arguments can contain USB provisioning keys or readable shell data.
  },
  plugins: {
    SystemBars: { style: 'DARK' },
  },
};

export default config;

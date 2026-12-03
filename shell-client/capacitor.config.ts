import type { CapacitorConfig } from '@capacitor/cli';

const config: CapacitorConfig = {
  appId: 'com.eirawalker.shell',
  appName: 'shell-client',
  webDir: 'dist',
  android: {
    allowMixedContent: false,
  },
};

export default config;

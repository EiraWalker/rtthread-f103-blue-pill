import type { CapacitorConfig } from '@capacitor/cli';

const config: CapacitorConfig = {
  appId: 'com.eirawalker.humidifier',
  appName: 'Humidifier Console',
  webDir: 'dist',
  android: {
    allowMixedContent: false,
  },
};

export default config;

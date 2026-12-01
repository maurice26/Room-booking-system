'use strict';

const path = require('node:path');
const { Client, LocalAuth } = require('whatsapp-web.js');
const qrcode = require('qrcode-terminal');
const { createGatewayServer } = require('./gateway');

const token = process.env.WHATSAPP_GATEWAY_TOKEN || '';
if (!token) {
    console.error('Set WHATSAPP_GATEWAY_TOKEN before starting the WhatsApp gateway.');
    process.exit(1);
}

const client = new Client({
    authStrategy: new LocalAuth({
        clientId: 'room-booking',
        dataPath: process.env.WHATSAPP_AUTH_DIR || path.join(__dirname, '.wwebjs_auth'),
    }),
    puppeteer: {
        headless: true,
    },
});

let ready = false;
client.on('qr', (qr) => {
    console.log('Scan this QR code from WhatsApp > Linked devices:');
    qrcode.generate(qr, { small: true });
});
client.on('authenticated', () => console.log('WhatsApp Web authenticated.'));
client.on('ready', () => {
    ready = true;
    console.log('WhatsApp gateway is connected and ready.');
});
client.on('auth_failure', () => {
    ready = false;
    console.error('WhatsApp Web authentication failed. Re-link the device and try again.');
});
client.on('disconnected', () => {
    ready = false;
    console.error('WhatsApp Web disconnected. The gateway is not accepting sends.');
});

const host = process.env.WHATSAPP_GATEWAY_HOST || '127.0.0.1';
const port = Number(process.env.WHATSAPP_GATEWAY_PORT || '3010');
const server = createGatewayServer({ client, token, isReady: () => ready });
server.listen(port, host, () => {
    console.log(`WhatsApp gateway listening on http://${host}:${port}`);
});

async function shutdown() {
    ready = false;
    server.close();
    try {
        await client.destroy();
    } catch {
        // The browser may already have disconnected.
    }
    process.exit(0);
}

process.on('SIGINT', shutdown);
process.on('SIGTERM', shutdown);

client.initialize().catch(async (error) => {
    ready = false;
    console.error('WhatsApp Web initialization failed (%s).', error.name || 'Error');
    try {
        await client.destroy();
    } catch {
        // Initialization may have failed before the browser started.
    }
    server.close(() => process.exit(1));
});

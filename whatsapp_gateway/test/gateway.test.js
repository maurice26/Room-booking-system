'use strict';

const { after, before, test } = require('node:test');
const assert = require('node:assert/strict');
const { createGatewayServer } = require('../gateway');

const token = 'test-gateway-secret';
let server;
let baseUrl;
let ready = true;
const calls = [];
const client = {
    info: {},
    async getNumberId(number) {
        calls.push(['lookup', number]);
        return { _serialized: `${number}@c.us` };
    },
    async sendMessage(recipient, message) {
        calls.push(['send', recipient, message]);
        return { id: { _serialized: 'mock-message-id' } };
    },
};

before(async () => {
    server = createGatewayServer({
        client,
        token,
        isReady: () => ready,
        logger: { error() {} },
    });
    await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
    baseUrl = `http://127.0.0.1:${server.address().port}`;
});

after(async () => {
    await new Promise((resolve) => server.close(resolve));
});

test('health endpoint reports readiness without exposing gateway credentials', async () => {
    const response = await fetch(`${baseUrl}/health`);
    assert.equal(response.status, 200);
    assert.deepEqual(await response.json(), { ready: true });
});

test('send endpoint rejects requests without the shared token', async () => {
    const response = await fetch(`${baseUrl}/send`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ to: '254712345678', message: 'Test' }),
    });
    assert.equal(response.status, 401);
});

test('send endpoint refuses delivery while WhatsApp Web is disconnected', async () => {
    ready = false;
    const response = await fetch(`${baseUrl}/send`, {
        method: 'POST',
        headers: {
            Authorization: `Bearer ${token}`,
            'Content-Type': 'application/json',
        },
        body: JSON.stringify({ to: '254712345678', message: 'Test' }),
    });
    ready = true;
    assert.equal(response.status, 503);
});

test('send endpoint validates and sends an international recipient', async () => {
    const response = await fetch(`${baseUrl}/send`, {
        method: 'POST',
        headers: {
            Authorization: `Bearer ${token}`,
            'Content-Type': 'application/json',
        },
        body: JSON.stringify({ to: '254712345678', message: 'Booking approved' }),
    });
    assert.equal(response.status, 200);
    assert.deepEqual(await response.json(), {
        status: 'sent',
        messageId: 'mock-message-id',
    });
    assert.deepEqual(calls, [
        ['lookup', '254712345678'],
        ['send', '254712345678@c.us', 'Booking approved'],
    ]);
});

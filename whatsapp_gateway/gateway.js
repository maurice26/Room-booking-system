'use strict';

const http = require('node:http');
const { timingSafeEqual } = require('node:crypto');
const { URL } = require('node:url');

const MAX_BODY_BYTES = 16 * 1024;
const MAX_MESSAGE_LENGTH = 4096;

function respond(response, status, payload) {
    response.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8' });
    response.end(JSON.stringify(payload));
}

function isAuthorized(request, expectedToken) {
    const header = request.headers.authorization || '';
    const prefix = 'Bearer ';
    if (!header.startsWith(prefix) || !expectedToken) return false;
    const provided = Buffer.from(header.slice(prefix.length));
    const expected = Buffer.from(expectedToken);
    return provided.length === expected.length && timingSafeEqual(provided, expected);
}

async function readJson(request) {
    const chunks = [];
    let size = 0;
    for await (const chunk of request) {
        size += chunk.length;
        if (size > MAX_BODY_BYTES) {
            const error = new Error('Request body is too large.');
            error.statusCode = 413;
            throw error;
        }
        chunks.push(chunk);
    }

    try {
        return JSON.parse(Buffer.concat(chunks).toString('utf8'));
    } catch {
        const error = new Error('Request body must be valid JSON.');
        error.statusCode = 400;
        throw error;
    }
}

function createGatewayServer({ client, token, isReady = () => Boolean(client.info), logger = console }) {
    return http.createServer(async (request, response) => {
        const pathname = new URL(request.url || '/', 'http://localhost').pathname;

        if (request.method === 'GET' && pathname === '/health') {
            return respond(response, 200, { ready: Boolean(isReady()) });
        }
        if (request.method !== 'POST' || pathname !== '/send') {
            return respond(response, 404, { error: 'Not found.' });
        }
        if (!isAuthorized(request, token)) {
            return respond(response, 401, { error: 'Unauthorized.' });
        }
        if (!isReady()) {
            return respond(response, 503, { error: 'WhatsApp Web is not connected yet.' });
        }
        if (!(request.headers['content-type'] || '').startsWith('application/json')) {
            return respond(response, 415, { error: 'Content-Type must be application/json.' });
        }

        let body;
        try {
            body = await readJson(request);
        } catch (error) {
            return respond(response, error.statusCode || 400, { error: error.message });
        }

        const recipient = typeof body.to === 'string' ? body.to : '';
        const message = typeof body.message === 'string' ? body.message.trim() : '';
        if (!/^[1-9]\d{7,14}$/.test(recipient)) {
            return respond(response, 400, { error: 'Recipient must be an international phone number in digits.' });
        }
        if (!message || message.length > MAX_MESSAGE_LENGTH) {
            return respond(response, 400, { error: 'Message must contain 1 to 4096 characters.' });
        }

        try {
            const contact = await client.getNumberId(recipient);
            if (!contact) {
                return respond(response, 422, { error: 'The recipient is not registered on WhatsApp.' });
            }
            const sent = await client.sendMessage(contact._serialized, message);
            return respond(response, 200, {
                status: 'sent',
                messageId: sent && sent.id ? sent.id._serialized || '' : '',
            });
        } catch (error) {
            logger.error('WhatsApp send failed in gateway (%s).', error.name || 'Error');
            return respond(response, 502, { error: 'WhatsApp Web could not send the message.' });
        }
    });
}

module.exports = { createGatewayServer };

const http = require("http");
const fs = require("fs");
const path = require("path");
const pino = require("pino");
const QRCode = require("qrcode");
const {
  default: makeWASocket,
  useMultiFileAuthState,
  DisconnectReason,
  fetchLatestBaileysVersion,
  Browsers,
} = require("@whiskeysockets/baileys");

const PORT = Number(process.env.BAILEYS_PORT || 3001);
const AUTH_DIR = path.join(__dirname, "baileys_auth");

let sock = null;
let status = "disconnected"; // disconnected | connecting | qr | connected
let qrDataUrl = null;
let connectedUser = null;

async function startSocket() {
  if (sock && (status === "connected" || status === "connecting" || status === "qr")) {
    return;
  }
  status = "connecting";
  qrDataUrl = null;

  const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR);
  const { version } = await fetchLatestBaileysVersion();

  sock = makeWASocket({
    version,
    auth: state,
    logger: pino({ level: "silent" }),
    printQRInTerminal: false,
    browser: Browsers.ubuntu("Chrome"),
    syncFullHistory: false,
    markOnlineOnConnect: false,
    generateHighQualityLinkPreview: false,
    shouldIgnoreJid: (jid) => jid?.endsWith("@g.us") || jid === "status@broadcast",
  });

  sock.ev.on("creds.update", saveCreds);

  sock.ev.on("connection.update", async (update) => {
    const { connection, lastDisconnect, qr } = update;

    if (qr) {
      status = "qr";
      qrDataUrl = await QRCode.toDataURL(qr);
    }

    if (connection === "open") {
      status = "connected";
      qrDataUrl = null;
      connectedUser = sock.user || null;
      console.log("WhatsApp connected:", connectedUser?.id);
      if (connectedUser?.id) {
        const selfJid = connectedUser.id.replace(/:\d+@/, "@");
        setTimeout(() => {
          sock.sendMessage(selfJid, { text: "Everything is working! WhatsApp bot is connected." }).catch((err) => {
            console.error("Failed to send self-check message:", err?.message || err);
          });
        }, 3000);
      }
    } else if (connection === "close") {
      const code = lastDisconnect?.error?.output?.statusCode;
      const shouldReconnect = code !== DisconnectReason.loggedOut;
      console.log("WhatsApp closed, code:", code, "reconnect:", shouldReconnect);
      status = "disconnected";
      qrDataUrl = null;
      connectedUser = null;
      sock = null;
      if (shouldReconnect) {
        setTimeout(startSocket, 3000);
      } else if (fs.existsSync(AUTH_DIR)) {
        fs.rmSync(AUTH_DIR, { recursive: true, force: true });
      }
    }
  });
}

function readJson(req) {
  return new Promise((resolve, reject) => {
    let body = "";
    req.on("data", (chunk) => (body += chunk));
    req.on("end", () => {
      try {
        resolve(body ? JSON.parse(body) : {});
      } catch (e) {
        reject(e);
      }
    });
  });
}

function sendJson(res, code, data) {
  res.writeHead(code, { "Content-Type": "application/json" });
  res.end(JSON.stringify(data));
}

const server = http.createServer(async (req, res) => {
  try {
    if (req.method === "GET" && req.url === "/status") {
      return sendJson(res, 200, { status, qrDataUrl, user: connectedUser });
    }

    if (req.method === "POST" && req.url === "/connect") {
      await startSocket();
      return sendJson(res, 200, { ok: true, status });
    }

    if (req.method === "POST" && req.url === "/send") {
      if (status !== "connected" || !sock) {
        return sendJson(res, 400, { ok: false, error: "WhatsApp not connected" });
      }
      const { phone, message } = await readJson(req);
      if (!phone || !message) {
        return sendJson(res, 400, { ok: false, error: "phone and message required" });
      }
      const digits = String(phone).replace(/\D/g, "");
      const jid = (digits.length === 10 ? `91${digits}` : digits) + "@s.whatsapp.net";
      const [waCheck] = await sock.onWhatsApp(jid);
      if (!waCheck?.exists) {
        return sendJson(res, 400, { ok: false, error: "not on WhatsApp" });
      }
      await sock.sendMessage(waCheck.jid, { text: message });
      return sendJson(res, 200, { ok: true, jid: waCheck.jid });
    }

    if (req.method === "POST" && req.url === "/logout") {
      if (sock) {
        await sock.logout().catch(() => {});
        sock = null;
      }
      status = "disconnected";
      qrDataUrl = null;
      connectedUser = null;
      if (fs.existsSync(AUTH_DIR)) {
        fs.rmSync(AUTH_DIR, { recursive: true, force: true });
      }
      return sendJson(res, 200, { ok: true });
    }

    sendJson(res, 404, { error: "Not found" });
  } catch (err) {
    console.error("Bridge error:", err);
    sendJson(res, 500, { ok: false, error: err.message });
  }
});

server.listen(PORT, "127.0.0.1", () => {
  console.log(`Baileys bridge listening on http://127.0.0.1:${PORT}`);
});

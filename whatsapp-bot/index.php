<?php
require_once __DIR__ . '/db.php';
$pdo = get_db();
$customers = load_customers();
$total = count($customers);
$sent = (int)$pdo->query("SELECT COUNT(*) FROM sent_messages")->fetchColumn();
$remaining = max(0, $total - $sent);
$logs = $pdo->query("SELECT phone, party_name, message, sent_at FROM sent_messages ORDER BY sent_at DESC LIMIT 30")->fetchAll(PDO::FETCH_ASSOC);
?>
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>WhatsApp Bot Tracker (Hostinger PHP + SQLite)</title>
  <style>
    body { font-family: system-ui, -apple-system, sans-serif; background: #0f172a; color: #e2e8f0; margin: 0; padding: 24px; }
    .container { max-width: 900px; margin: 0 auto; }
    h1 { font-size: 1.5rem; color: #38bdf8; margin-bottom: 16px; }
    .grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 16px; margin-bottom: 20px; }
    .card { background: #1e293b; border: 1px solid #334155; border-radius: 12px; padding: 18px; }
    .stat { font-size: 1.8rem; font-weight: 700; }
    .label { font-size: 0.85rem; color: #94a3b8; }
    .log-item { border-bottom: 1px solid #334155; padding: 10px 0; font-size: 0.9rem; }
  </style>
</head>
<body>
  <div class="container">
    <h1>WhatsApp Bot — Hostinger SQLite Tracker</h1>
    <div class="grid">
      <div class="card"><div class="stat"><?= $total ?></div><div class="label">Total Vendors</div></div>
      <div class="card"><div class="stat" style="color:#4ade80;"><?= $sent ?></div><div class="label">Already Messaged</div></div>
      <div class="card"><div class="stat" style="color:#38bdf8;"><?= $remaining ?></div><div class="label">Remaining</div></div>
    </div>
    <div class="card">
      <div class="label" style="margin-bottom:8px;">Recent Sent Messages (Never Re-Messaged)</div>
      <?php if (empty($logs)): ?>
        <p class="label">No messages sent yet.</p>
      <?php else: ?>
        <?php foreach ($logs as $l): ?>
          <div class="log-item">
            <strong><?= htmlspecialchars($l['party_name']) ?></strong> (<?= htmlspecialchars($l['phone']) ?>)
            <span class="label"><?= htmlspecialchars($l['sent_at']) ?></span><br/>
            <span><?= nl2br(htmlspecialchars($l['message'])) ?></span>
          </div>
        <?php endforeach; ?>
      <?php endif; ?>
    </div>
  </div>
</body>
</html>

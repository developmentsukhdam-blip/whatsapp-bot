<?php
header('Content-Type: application/json');
require_once __DIR__ . '/db.php';

$pdo = get_db();
$action = $_GET['action'] ?? 'stats';

if ($action === 'stats') {
    $customers = load_customers();
    $sentCount = (int)$pdo->query("SELECT COUNT(*) FROM sent_messages")->fetchColumn();
    $logs = $pdo->query("SELECT phone, party_name, message, sent_at FROM sent_messages ORDER BY sent_at DESC LIMIT 20")->fetchAll(PDO::FETCH_ASSOC);

    echo json_encode([
        'total_vendors' => count($customers),
        'sent_count' => $sentCount,
        'remaining' => max(0, count($customers) - $sentCount),
        'logs' => $logs,
    ]);
    exit;
}

if ($action === 'next_target') {
    $customers = load_customers();
    $sentPhones = $pdo->query("SELECT phone FROM sent_messages")->fetchAll(PDO::FETCH_COLUMN);
    $sentMap = array_flip($sentPhones);

    foreach ($customers as $c) {
        if (!isset($sentMap[$c['phone']])) {
            echo json_encode([
                'ok' => true,
                'target' => $c,
                'ready_stock' => array_slice(load_ready_stock(), 0, 15),
            ]);
            exit;
        }
    }
    echo json_encode(['ok' => false, 'message' => 'All customers/vendors have been messaged']);
    exit;
}

if ($action === 'mark_sent' && $_SERVER['REQUEST_METHOD'] === 'POST') {
    $input = json_decode(file_get_contents('php://input'), true) ?: [];
    $phone = trim($input['phone'] ?? '');
    $partyName = trim($input['party_name'] ?? '');
    $message = trim($input['message'] ?? '');

    if ($phone === '') {
        http_response_code(400);
        echo json_encode(['ok' => false, 'error' => 'phone is required']);
        exit;
    }

    $stmt = $pdo->prepare("INSERT OR IGNORE INTO sent_messages (phone, party_name, message, sent_at) VALUES (?, ?, ?, ?)");
    $stmt->execute([$phone, $partyName, $message, date('Y-m-d H:i:s')]);
    echo json_encode(['ok' => true]);
    exit;
}

http_response_code(404);
echo json_encode(['ok' => false, 'error' => 'Unknown action']);

<?php
// Pure PHP SQLite helper for Hostinger
function get_db(): PDO {
    $dbPath = __DIR__ . '/sent_log.db';
    $pdo = new PDO('sqlite:' . $dbPath);
    $pdo->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
    $pdo->exec("
        CREATE TABLE IF NOT EXISTS sent_messages (
            phone TEXT PRIMARY KEY,
            party_name TEXT,
            message TEXT,
            sent_at TEXT
        )
    ");
    return $pdo;
}

function load_customers(): array {
    $file = __DIR__ . '/customers_vendors.csv';
    if (!file_exists($file)) return [];
    $rows = [];
    if (($handle = fopen($file, 'r')) !== false) {
        $header = fgetcsv($handle);
        while (($data = fgetcsv($handle)) !== false) {
            if (count($data) < 2) continue;
            $name = trim($data[0]);
            $phones = array_filter(array_map('trim', explode(',', $data[1])));
            $items = isset($data[4]) ? trim($data[4]) : '';
            if ($name !== '' && !empty($phones)) {
                $rows[] = [
                    'name' => $name,
                    'phone' => reset($phones),
                    'items' => $items,
                ];
            }
        }
        fclose($handle);
    }
    return $rows;
}

function load_ready_stock(): array {
    $file = __DIR__ . '/finished_goods.csv';
    if (!file_exists($file)) return [];
    $items = [];
    if (($handle = fopen($file, 'r')) !== false) {
        $header = fgetcsv($handle);
        $idxCode = array_search('Item Code', $header);
        $idxName = array_search('Name', $header);
        $idxStock = array_search('Stock On Hand', $header);
        $idxPrice = array_search('Selling Price', $header);
        while (($data = fgetcsv($handle)) !== false) {
            $stock = (float)($data[$idxStock] ?? 0);
            if ($stock > 0) {
                $items[] = [
                    'code' => $data[$idxCode] ?? '',
                    'name' => $data[$idxName] ?? '',
                    'stock' => $stock,
                    'price' => $data[$idxPrice] ?? '0',
                ];
            }
        }
        fclose($handle);
    }
    return $items;
}

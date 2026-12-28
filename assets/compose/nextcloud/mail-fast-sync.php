<?php
declare(strict_types=1);

/**
 * Low-priority incremental IMAP sync + stale-sync watchdog for Nextcloud Mail.
 * Discovers all configured accounts dynamically from Nextcloud's database,
 * runs `occ mail:account:sync <id>` with a per-account timeout so one slow
 * provider cannot block others, and emits a Nextcloud notification if any
 * account fails or stops syncing past the staleness threshold.
 */

$configPath = '/var/www/html/config/config.php';
if (!is_readable($configPath)) {
    exit(0);
}

$CONFIG = [];
require $configPath;
if (empty($CONFIG['installed'])) {
    exit(0);
}

$dbType = (string)($CONFIG['dbtype'] ?? 'pgsql');
$dbHost = (string)($CONFIG['dbhost'] ?? 'postgres');
$dbName = (string)($CONFIG['dbname'] ?? 'nextcloud');
$dbUser = (string)($CONFIG['dbuser'] ?? '');
$dbPass = (string)($CONFIG['dbpassword'] ?? '');
$prefix = (string)($CONFIG['dbtableprefix'] ?? 'oc_');

$perAccountTimeout = max(15, (int)(getenv('NEXTCLOUD_MAIL_SYNC_TIMEOUT_SEC') ?: 45));
$staleThresholdSec = max(300, (int)(getenv('NEXTCLOUD_MAIL_STALE_ALERT_SEC') ?: 1800));
$alertCooldownSec  = max(600, (int)(getenv('NEXTCLOUD_MAIL_ALERT_COOLDOWN_SEC') ?: 3600));

try {
    if ($dbType === 'pgsql') {
        $dsn = sprintf('pgsql:host=%s;dbname=%s;sslmode=require', $dbHost, $dbName);
        try {
            $pdo = new PDO($dsn, $dbUser, $dbPass, [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
        } catch (Throwable) {
            $dsn = sprintf('pgsql:host=%s;dbname=%s', $dbHost, $dbName);
            $pdo = new PDO($dsn, $dbUser, $dbPass, [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
        }
    } elseif ($dbType === 'mysql') {
        $dsn = sprintf('mysql:host=%s;dbname=%s;charset=utf8mb4', $dbHost, $dbName);
        $pdo = new PDO($dsn, $dbUser, $dbPass, [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
    } else {
        exit(0);
    }
} catch (Throwable $e) {
    fwrite(STDERR, "[mail-fast-sync] DB connection failed: {$e->getMessage()}\n");
    exit(1);
}

$accountsTable = $prefix . 'mail_accounts';
try {
    $stmt = $pdo->query("SELECT id, user_id, email, last_mailbox_sync FROM {$accountsTable} ORDER BY id");
    $accounts = $stmt ? $stmt->fetchAll(PDO::FETCH_ASSOC) : [];
} catch (Throwable $e) {
    // Mail app not installed or table not created yet.
    exit(0);
}

if (!$accounts) {
    exit(0);
}

$now = time();

function maybeAlert(int $accountId, string $userId, string $email, string $reason, int $cooldownSec): void {
    $stampFile = "/tmp/mail-sync-alert-{$accountId}.ts";
    $now = time();
    if (is_file($stampFile)) {
        $last = (int)trim((string)@file_get_contents($stampFile));
        if ($last > 0 && ($now - $last) < $cooldownSec) {
            return;
        }
    }
    @file_put_contents($stampFile, (string)$now);
    $title = sprintf('Mail sync alert: %s', $email);
    $cmd = sprintf(
        'php /var/www/html/occ notification:generate %s %s -l %s --no-ansi >/dev/null 2>&1',
        escapeshellarg($userId),
        escapeshellarg($title),
        escapeshellarg($reason)
    );
    exec($cmd);
    fwrite(STDERR, sprintf("[mail-fast-sync] ALERT account=%d email=%s reason=%s\n", $accountId, $email, $reason));
}

foreach ($accounts as $acc) {
    $id = (int)$acc['id'];
    $userId = (string)$acc['user_id'];
    $email = (string)$acc['email'];

    $cmd = sprintf(
        'timeout %d php /var/www/html/occ mail:account:sync %d --quiet --no-ansi 2>&1',
        $perAccountTimeout,
        $id
    );
    $out = [];
    $rc = 0;
    exec($cmd, $out, $rc);

    $failFile = "/tmp/mail-sync-fail-{$id}.cnt";
    if ($rc !== 0) {
        $fails = (is_file($failFile) ? (int)trim((string)@file_get_contents($failFile)) : 0) + 1;
        @file_put_contents($failFile, (string)$fails);
        $detail = trim(implode(' | ', array_slice($out, 0, 3)));
        fwrite(STDERR, sprintf("[mail-fast-sync] WARN account=%d email=%s rc=%d fails=%d %s\n", $id, $email, $rc, $fails, $detail));
        if ($fails >= 3) {
            maybeAlert(
                $id,
                $userId,
                $email,
                sprintf('IMAP sync failed %d consecutive times (exit %d). Check credentials or OAuth token.', $fails, $rc),
                $alertCooldownSec
            );
        }
        continue;
    }

    @unlink($failFile);

    // Re-check last_mailbox_sync after sync to detect silent auth skips.
    try {
        $check = $pdo->prepare("SELECT last_mailbox_sync FROM {$accountsTable} WHERE id = ?");
        $check->execute([$id]);
        $lastSync = (int)$check->fetchColumn();
        if ($lastSync > 0 && ($now - $lastSync) > $staleThresholdSec) {
            $staleMin = (int)floor(($now - $lastSync) / 60);
            maybeAlert(
                $id,
                $userId,
                $email,
                sprintf('Account has not updated its mailbox sync for %d minutes. Re-check IMAP/OAuth status.', $staleMin),
                $alertCooldownSec
            );
        } else {
            @unlink("/tmp/mail-sync-alert-{$id}.ts");
        }
    } catch (Throwable) {
        // Non-fatal
    }
}

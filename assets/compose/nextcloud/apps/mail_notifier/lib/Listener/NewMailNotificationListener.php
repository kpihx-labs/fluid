<?php

declare(strict_types=1);

namespace OCA\MailNotifier\Listener;

use OCA\MailNotifier\AppInfo\Application;
use OCP\EventDispatcher\Event;
use OCP\EventDispatcher\IEventListener;
use OCP\IDBConnection;
use OCP\Notification\IManager as INotificationManager;
use Psr\Log\LoggerInterface;

/**
 * Emits a standard Nextcloud notification (internal bell + WebPush) whenever
 * the Mail app synchronizes a new recent incoming email.
 */
class NewMailNotificationListener implements IEventListener {
	private const MAX_AGE_SECONDS = 86400;

	public function __construct(
		private IDBConnection $db,
		private INotificationManager $notificationManager,
		private LoggerInterface $logger,
	) {
	}

	public function handle(Event $event): void {
		if (!method_exists($event, 'getWebhookSerializable')) {
			return;
		}

		try {
			$data = $event->getWebhookSerializable();
			$accountId = (int)($data['accountId'] ?? 0);
			$mailboxId = (int)($data['mailboxId'] ?? 0);
			$messageId = (int)($data['messageId'] ?? 0);
			$sentAt = (int)($data['sentAt'] ?? 0);
			$subject = trim((string)($data['subject'] ?? ''));

			if ($accountId <= 0 || $messageId <= 0) {
				return;
			}

			// Ignore old messages from initial/historical IMAP syncs
			if ($sentAt > 0 && (time() - $sentAt) > self::MAX_AGE_SECONDS) {
				return;
			}

			$qb = $this->db->getQueryBuilder();
			$qb->select('user_id', 'email', 'sent_mailbox_id', 'drafts_mailbox_id', 'trash_mailbox_id', 'junk_mailbox_id')
				->from('mail_accounts')
				->where($qb->expr()->eq('id', $qb->createNamedParameter($accountId)));
			$account = $qb->executeQuery()->fetch();
			if (!$account || empty($account['user_id'])) {
				return;
			}

			// Skip Sent / Drafts / Trash / Junk mailboxes
			$ignoredMailboxes = array_filter([
				(int)($account['sent_mailbox_id'] ?? 0),
				(int)($account['drafts_mailbox_id'] ?? 0),
				(int)($account['trash_mailbox_id'] ?? 0),
				(int)($account['junk_mailbox_id'] ?? 0),
			]);
			if (in_array($mailboxId, $ignoredMailboxes, true)) {
				return;
			}

			$notification = $this->notificationManager->createNotification();
			$notification
				->setApp(Application::APP_ID)
				->setUser((string)$account['user_id'])
				->setDateTime(new \DateTime())
				->setObject('message', (string)$messageId)
				->setSubject('new_mail', [
					'subject' => $subject !== '' ? $subject : '(No subject)',
					'account' => (string)($account['email'] ?? ''),
					'mailboxId' => (string)$mailboxId,
					'messageId' => (string)$messageId,
				]);

			$this->notificationManager->notify($notification);
		} catch (\Throwable $e) {
			$this->logger->error('mail_notifier failed: ' . $e->getMessage(), ['exception' => $e]);
		}
	}
}

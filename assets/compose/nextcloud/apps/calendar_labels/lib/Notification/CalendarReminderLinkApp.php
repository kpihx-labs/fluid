<?php

declare(strict_types=1);

namespace OCA\CalendarLabels\Notification;

use OCP\IDBConnection;
use OCP\IURLGenerator;
use OCP\Notification\IApp;
use OCP\Notification\INotification;
use Psr\Log\LoggerInterface;

/**
 * Enriches Nextcloud DAV calendar_reminder notifications with a direct
 * Calendar event deep link (/apps/calendar/edit/{objectId}) because core
 * OCA\DAV\CalDAV\Reminder\PushProvider leaves the notification link empty.
 */
class CalendarReminderLinkApp implements IApp {
	public function __construct(
		private IDBConnection $db,
		private IURLGenerator $urlGenerator,
		private LoggerInterface $logger,
	) {
	}

	public function notify(INotification $notification): void {
		if ($notification->getApp() !== 'dav' || $notification->getSubject() !== 'calendar_reminder') {
			return;
		}
		if ($notification->getLink() !== '') {
			return;
		}

		$userId = $notification->getUser();
		$uidHash = $notification->getObjectId();
		if ($userId === '' || $uidHash === '') {
			return;
		}

		try {
			$objectId = $this->resolveCalendarObjectId($userId, $uidHash);
			if ($objectId === null) {
				return;
			}

			$link = $this->urlGenerator->linkToRouteAbsolute('calendar.view.direct.edit', [
				'objectId' => $objectId,
			]);
			if ($link === '') {
				return;
			}

			$notification->setLink($link);
			$this->backfillStoredNotificationLink($userId, $uidHash, $link);
		} catch (\Throwable $e) {
			$this->logger->warning('calendar_labels: failed to resolve reminder deep link: ' . $e->getMessage());
		}
	}

	public function markProcessed(INotification $notification): void {
	}

	public function getCount(INotification $notification): int {
		return 0;
	}

	private function resolveCalendarObjectId(string $userId, string $uidHash): ?int {
		$principal = 'principals/users/' . $userId;
		$qb = $this->db->getQueryBuilder();
		$qb->select('co.id', 'co.uid')
			->from('calendarobjects', 'co')
			->innerJoin('co', 'calendars', 'c', $qb->expr()->eq('co.calendarid', 'c.id'))
			->where($qb->expr()->eq('c.principaluri', $qb->createNamedParameter($principal)));

		$result = $qb->executeQuery();
		while ($row = $result->fetch()) {
			$uid = (string)($row['uid'] ?? '');
			if ($uid !== '' && hash('sha256', $uid, false) === $uidHash) {
				$result->closeCursor();
				return (int)$row['id'];
			}
		}
		$result->closeCursor();
		return null;
	}

	private function backfillStoredNotificationLink(string $userId, string $uidHash, string $link): void {
		$qb = $this->db->getQueryBuilder();
		$qb->update('notifications')
			->set('link', $qb->createNamedParameter($link))
			->where($qb->expr()->eq('user', $qb->createNamedParameter($userId)))
			->andWhere($qb->expr()->eq('app', $qb->createNamedParameter('dav')))
			->andWhere($qb->expr()->eq('subject', $qb->createNamedParameter('calendar_reminder')))
			->andWhere($qb->expr()->eq('object_id', $qb->createNamedParameter($uidHash)))
			->andWhere($qb->expr()->orX(
				$qb->expr()->eq('link', $qb->createNamedParameter('')),
				$qb->expr()->isNull('link')
			));
		$qb->executeStatement();
	}
}

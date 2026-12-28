<?php

declare(strict_types=1);

namespace OCA\CalendarNotifier\BackgroundJob;

use DateTimeImmutable;
use DateTimeZone;
use OCA\CalendarNotifier\AppInfo\Application;
use OCP\AppFramework\Utility\ITimeFactory;
use OCP\BackgroundJob\IJob;
use OCP\BackgroundJob\TimedJob;
use OCP\IConfig;
use OCP\IDBConnection;
use OCP\Notification\IManager as INotificationManager;
use Psr\Log\LoggerInterface;
use Sabre\VObject\Reader;

/**
 * Emits standard Nextcloud notifications 1 hour before and at start time
 * for every event occurrence across both local and subscribed calendars.
 */
class CalendarReminderJob extends TimedJob {
	private const INTERVAL_SECONDS = 300;
	private const CATCHUP_WINDOW_SECONDS = 600;
	private const LOOKAHEAD_SECONDS = 4200;
	private const DEDUP_RETENTION_SECONDS = 172800;
	private const CONFIG_KEY_SENT = 'sent_keys';
	private const OFFSETS = [
		'before_1h' => 3600,
		'at_start' => 0,
	];

	public function __construct(
		ITimeFactory $time,
		private IDBConnection $db,
		private INotificationManager $notificationManager,
		private IConfig $config,
		private LoggerInterface $logger,
	) {
		parent::__construct($time);
		$this->setInterval(self::INTERVAL_SECONDS);
		$this->setTimeSensitivity(IJob::TIME_SENSITIVE);
	}

	protected function run(mixed $argument): void {
		$now = $this->time->getTime();
		$windowStartTs = $now - self::CATCHUP_WINDOW_SECONDS;
		$windowEndTs = $now + self::LOOKAHEAD_SECONDS;
		$windowStart = (new DateTimeImmutable('@' . $windowStartTs))->setTimezone(new DateTimeZone('UTC'));
		$windowEnd = (new DateTimeImmutable('@' . $windowEndTs))->setTimezone(new DateTimeZone('UTC'));

		$sent = $this->loadSentKeys($now);
		$sentDirty = false;

		$sources = $this->loadCalendarSources();
		if (empty($sources)) {
			return;
		}

		$qb = $this->db->getQueryBuilder();
		$qb->select('id', 'calendarid', 'calendartype', 'uri', 'calendardata')
			->from('calendarobjects')
			->where($qb->expr()->isNull('deleted_at'))
			->andWhere($qb->expr()->lte('firstoccurence', $qb->createNamedParameter($windowEndTs)))
			->andWhere($qb->expr()->gte('lastoccurence', $qb->createNamedParameter($windowStartTs)));

		$result = $qb->executeQuery();
		while ($row = $result->fetch()) {
			$calKey = (int)$row['calendartype'] . ':' . (int)$row['calendarid'];
			if (!isset($sources[$calKey])) {
				continue;
			}
			$source = $sources[$calKey];
			$userId = $source['user_id'];
			$calendarName = $source['displayname'];

			$raw = $row['calendardata'];
			if (is_resource($raw)) {
				$raw = stream_get_contents($raw);
			}
			if (!is_string($raw) || $raw === '') {
				continue;
			}

			try {
				$vcal = Reader::read($raw, Reader::OPTION_FORGIVING);
				$userTz = $this->userTimezone($userId);
				$expanded = $vcal->expand($windowStart, $windowEnd, $userTz);
				if (!isset($expanded->VEVENT)) {
					continue;
				}
				foreach ($expanded->VEVENT as $vevent) {
					if (!isset($vevent->DTSTART)) {
						continue;
					}
					$dtStart = $vevent->DTSTART->getDateTime($userTz);
					$startTs = $dtStart->getTimestamp();
					$uid = isset($vevent->UID) ? trim((string)$vevent->UID) : (string)$row['uri'];
					$summary = isset($vevent->SUMMARY) ? trim((string)$vevent->SUMMARY) : '(No title)';
					$location = isset($vevent->LOCATION) ? trim((string)$vevent->LOCATION) : '';
					$formattedStart = $dtStart->setTimezone($userTz)->format('H:i');

					foreach (self::OFFSETS as $phase => $offsetSeconds) {
						$triggerTs = $startTs - $offsetSeconds;
						if ($triggerTs > $now || $triggerTs < ($now - self::CATCHUP_WINDOW_SECONDS)) {
							continue;
						}
						$dedupKey = sha1($userId . '|' . $calKey . '|' . $uid . '|' . $startTs . '|' . $phase);
						if (isset($sent[$dedupKey])) {
							continue;
						}

						$notification = $this->notificationManager->createNotification();
						$notification
							->setApp(Application::APP_ID)
							->setUser($userId)
							->setDateTime(new \DateTime())
							->setObject('event', substr($dedupKey, 0, 32))
							->setSubject($phase, [
								'summary' => $summary !== '' ? $summary : '(No title)',
								'calendar' => $calendarName,
								'start' => $formattedStart,
								'location' => $location,
								'timestamp' => (string)$startTs,
							]);

						$this->notificationManager->notify($notification);
						$sent[$dedupKey] = $now + self::DEDUP_RETENTION_SECONDS;
						$sentDirty = true;
					}
				}
			} catch (\Throwable $e) {
				$this->logger->warning(
					'calendar_notifier skipped object ' . $row['id'] . ': ' . $e->getMessage()
				);
			}
		}
		$result->closeCursor();

		if ($sentDirty) {
			$this->saveSentKeys($sent);
		}
	}

	/**
	 * @return array<string, array{user_id: string, displayname: string}>
	 */
	private function loadCalendarSources(): array {
		$sources = [];

		// Local calendars (calendartype = 0)
		$qb = $this->db->getQueryBuilder();
		$qb->select('id', 'principaluri', 'displayname')->from('calendars');
		$res = $qb->executeQuery();
		while ($row = $res->fetch()) {
			$userId = $this->extractUserId((string)($row['principaluri'] ?? ''));
			if ($userId === null) {
				continue;
			}
			$sources['0:' . (int)$row['id']] = [
				'user_id' => $userId,
				'displayname' => trim((string)($row['displayname'] ?? '')) ?: 'Calendar',
			];
		}
		$res->closeCursor();

		// Subscribed calendars (calendartype = 1)
		$qb2 = $this->db->getQueryBuilder();
		$qb2->select('id', 'principaluri', 'displayname')->from('calendarsubscriptions');
		$res2 = $qb2->executeQuery();
		while ($row = $res2->fetch()) {
			$userId = $this->extractUserId((string)($row['principaluri'] ?? ''));
			if ($userId === null) {
				continue;
			}
			$sources['1:' . (int)$row['id']] = [
				'user_id' => $userId,
				'displayname' => trim((string)($row['displayname'] ?? '')) ?: 'Subscribed Calendar',
			];
		}
		$res2->closeCursor();

		return $sources;
	}

	private function extractUserId(string $principalUri): ?string {
		$prefix = 'principals/users/';
		if (!str_starts_with($principalUri, $prefix)) {
			return null;
		}
		$userId = substr($principalUri, strlen($prefix));
		return $userId !== '' ? $userId : null;
	}

	private function userTimezone(string $userId): DateTimeZone {
		$tzName = $this->config->getUserValue($userId, 'core', 'timezone', '');
		if ($tzName === '') {
			$tzName = date_default_timezone_get() ?: 'UTC';
		}
		try {
			return new DateTimeZone($tzName);
		} catch (\Throwable) {
			return new DateTimeZone('UTC');
		}
	}

	/**
	 * @return array<string, int>
	 */
	private function loadSentKeys(int $now): array {
		$raw = $this->config->getAppValue(Application::APP_ID, self::CONFIG_KEY_SENT, '{}');
		$decoded = json_decode($raw, true);
		if (!is_array($decoded)) {
			return [];
		}
		$pruned = [];
		foreach ($decoded as $key => $expiresAt) {
			if (is_string($key) && is_numeric($expiresAt) && (int)$expiresAt > $now) {
				$pruned[$key] = (int)$expiresAt;
			}
		}
		return $pruned;
	}

	/**
	 * @param array<string, int> $sent
	 */
	private function saveSentKeys(array $sent): void {
		$encoded = json_encode($sent);
		if ($encoded !== false) {
			$this->config->setAppValue(Application::APP_ID, self::CONFIG_KEY_SENT, $encoded);
		}
	}
}

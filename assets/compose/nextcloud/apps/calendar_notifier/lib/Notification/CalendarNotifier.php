<?php

declare(strict_types=1);

namespace OCA\CalendarNotifier\Notification;

use OCA\CalendarNotifier\AppInfo\Application;
use OCP\IURLGenerator;
use OCP\Notification\INotification;
use OCP\Notification\INotifier;
use OCP\Notification\UnknownNotificationException;

class CalendarNotifier implements INotifier {
	public function __construct(
		private IURLGenerator $urlGenerator,
	) {
	}

	public function getID(): string {
		return Application::APP_ID;
	}

	public function getName(): string {
		return 'Calendar';
	}

	public function prepare(INotification $notification, string $languageCode): INotification {
		if ($notification->getApp() !== Application::APP_ID) {
			throw new UnknownNotificationException();
		}

		$subjectKey = $notification->getSubject();
		if ($subjectKey !== 'before_1h' && $subjectKey !== 'at_start') {
			throw new UnknownNotificationException();
		}

		$params = $notification->getSubjectParameters();
		$summary = trim((string)($params['summary'] ?? '(No title)'));
		$calendar = trim((string)($params['calendar'] ?? 'Calendar'));
		$start = trim((string)($params['start'] ?? ''));
		$location = trim((string)($params['location'] ?? ''));

		$prefix = $subjectKey === 'before_1h' ? 'Dans 1h' : 'Maintenant';
		$notification->setParsedSubject($prefix . ' : ' . $summary);

		$parts = array_values(array_filter([$calendar, $start, $location], static fn(string $v): bool => $v !== ''));
		if (!empty($parts)) {
			$notification->setParsedMessage(implode(' · ', $parts));
		}

		try {
			$link = $this->urlGenerator->linkToRouteAbsolute('calendar.view.index');
			$notification->setLink($link);
			$notification->setIcon($this->urlGenerator->getAbsoluteURL(
				$this->urlGenerator->imagePath('calendar', 'app.svg')
			));
		} catch (\Throwable) {
		}

		return $notification;
	}
}

<?php

declare(strict_types=1);

namespace OCA\MailNotifier\Notification;

use OCA\MailNotifier\AppInfo\Application;
use OCP\IURLGenerator;
use OCP\Notification\INotification;
use OCP\Notification\INotifier;
use OCP\Notification\UnknownNotificationException;

class MailNotifier implements INotifier {
	public function __construct(
		private IURLGenerator $urlGenerator,
	) {
	}

	public function getID(): string {
		return Application::APP_ID;
	}

	public function getName(): string {
		return 'Mail';
	}

	public function prepare(INotification $notification, string $languageCode): INotification {
		if ($notification->getApp() !== Application::APP_ID || $notification->getSubject() !== 'new_mail') {
			throw new UnknownNotificationException();
		}

		$params = $notification->getSubjectParameters();
		$subject = (string)($params['subject'] ?? '(No subject)');
		$account = (string)($params['account'] ?? '');
		$mailboxId = (string)($params['mailboxId'] ?? '');
		$messageId = (string)($params['messageId'] ?? '');

		$notification->setParsedSubject($subject);
		if ($account !== '') {
			$notification->setParsedMessage($account);
		}

		try {
			if ($messageId !== '') {
				$notification->setLink(
					$this->urlGenerator->linkToRouteAbsolute('mail.deep_link.open', ['messageId' => (int)$messageId])
				);
			} else {
				$notification->setLink($this->urlGenerator->linkToRouteAbsolute('mail.page.index'));
			}
			$notification->setIcon($this->urlGenerator->getAbsoluteURL(
				$this->urlGenerator->imagePath('mail', 'mail.svg')
			));
		} catch (\Throwable) {
		}

		return $notification;
	}
}

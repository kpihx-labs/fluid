<?php

declare(strict_types=1);

namespace OCA\MailNotifier\AppInfo;

use OCA\MailNotifier\Listener\NewMailNotificationListener;
use OCA\MailNotifier\Notification\MailNotifier;
use OCP\AppFramework\App;
use OCP\AppFramework\Bootstrap\IBootContext;
use OCP\AppFramework\Bootstrap\IBootstrap;
use OCP\AppFramework\Bootstrap\IRegistrationContext;

class Application extends App implements IBootstrap {
	public const APP_ID = 'mail_notifier';

	public function __construct(array $urlParams = []) {
		parent::__construct(self::APP_ID, $urlParams);
	}

	public function register(IRegistrationContext $context): void {
		if (class_exists('OCA\\Mail\\Events\\NewMessageReceivedEvent')) {
			$context->registerEventListener(
				'OCA\\Mail\\Events\\NewMessageReceivedEvent',
				NewMailNotificationListener::class
			);
		}
		$context->registerNotifierService(MailNotifier::class);
	}

	public function boot(IBootContext $context): void {
	}
}

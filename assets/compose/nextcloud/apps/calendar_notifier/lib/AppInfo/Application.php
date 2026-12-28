<?php

declare(strict_types=1);

namespace OCA\CalendarNotifier\AppInfo;

use OCA\CalendarNotifier\Listener\InjectSyncButtonListener;
use OCA\CalendarNotifier\Notification\CalendarNotifier;
use OCP\AppFramework\App;
use OCP\AppFramework\Bootstrap\IBootContext;
use OCP\AppFramework\Bootstrap\IBootstrap;
use OCP\AppFramework\Bootstrap\IRegistrationContext;
use OCP\AppFramework\Http\Events\BeforeTemplateRenderedEvent;

class Application extends App implements IBootstrap {
	public const APP_ID = 'calendar_notifier';

	public function __construct(array $urlParams = []) {
		parent::__construct(self::APP_ID, $urlParams);
	}

	public function register(IRegistrationContext $context): void {
		$context->registerNotifierService(CalendarNotifier::class);
		$context->registerEventListener(
			BeforeTemplateRenderedEvent::class,
			InjectSyncButtonListener::class
		);
	}

	public function boot(IBootContext $context): void {
	}
}

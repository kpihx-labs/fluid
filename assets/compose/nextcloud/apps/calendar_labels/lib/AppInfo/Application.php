<?php

declare(strict_types=1);

namespace OCA\CalendarLabels\AppInfo;

use OCA\CalendarLabels\Listener\InjectAssetsListener;
use OCA\CalendarLabels\Notification\CalendarReminderLinkApp;
use OCP\AppFramework\App;
use OCP\AppFramework\Bootstrap\IBootContext;
use OCP\AppFramework\Bootstrap\IBootstrap;
use OCP\AppFramework\Bootstrap\IRegistrationContext;
use OCP\AppFramework\Http\Events\BeforeTemplateRenderedEvent;
use OCP\Notification\IManager as INotificationManager;

class Application extends App implements IBootstrap {
	public const APP_ID = 'calendar_labels';

	public function __construct(array $urlParams = []) {
		parent::__construct(self::APP_ID, $urlParams);
	}

	public function register(IRegistrationContext $context): void {
		$context->registerEventListener(
			BeforeTemplateRenderedEvent::class,
			InjectAssetsListener::class
		);
	}

	public function boot(IBootContext $context): void {
		$container = $context->getServerContainer();
		if ($container->has(INotificationManager::class)) {
			/** @var INotificationManager $manager */
			$manager = $container->get(INotificationManager::class);
			$manager->registerApp(CalendarReminderLinkApp::class);
		}
	}
}

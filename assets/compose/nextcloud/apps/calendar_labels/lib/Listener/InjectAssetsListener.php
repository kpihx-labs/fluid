<?php

declare(strict_types=1);

namespace OCA\CalendarLabels\Listener;

use OCA\CalendarLabels\AppInfo\Application;
use OCP\AppFramework\Http\Events\BeforeTemplateRenderedEvent;
use OCP\EventDispatcher\Event;
use OCP\EventDispatcher\IEventListener;
use OCP\IRequest;
use OCP\IUserSession;
use OCP\Util;

/**
 * Injects Calendar Labels assets only when an authenticated user renders
 * the Nextcloud Calendar (or Tasks) web interface.
 *
 * @template-implements IEventListener<BeforeTemplateRenderedEvent>
 */
class InjectAssetsListener implements IEventListener {
	private const TARGET_APPS = ['calendar', 'tasks'];

	public function __construct(
		private IRequest $request,
		private IUserSession $userSession,
	) {
	}

	public function handle(Event $event): void {
		if (!($event instanceof BeforeTemplateRenderedEvent)) {
			return;
		}
		if (!$event->isLoggedIn() || $this->userSession->getUser() === null) {
			return;
		}

		$path = $this->request->getPathInfo();
		$isTarget = false;
		foreach (self::TARGET_APPS as $app) {
			if (str_starts_with($path, '/apps/' . $app)) {
				$isTarget = true;
				break;
			}
		}

		if (!$isTarget) {
			return;
		}

		Util::addStyle(Application::APP_ID, 'calendar-labels');
		Util::addScript(Application::APP_ID, 'calendar-labels');
	}
}

<?php

declare(strict_types=1);

namespace OCA\CalendarNotifier\Listener;

use OCA\CalendarNotifier\AppInfo\Application;
use OCP\AppFramework\Http\Events\BeforeTemplateRenderedEvent;
use OCP\EventDispatcher\Event;
use OCP\EventDispatcher\IEventListener;
use OCP\IRequest;
use OCP\IUserSession;
use OCP\Util;

/**
 * Injects the manual Google/CalDAV sync button into Nextcloud Calendar.
 *
 * @template-implements IEventListener<BeforeTemplateRenderedEvent>
 */
class InjectSyncButtonListener implements IEventListener {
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
		if (!str_starts_with($path, '/apps/calendar')) {
			return;
		}
		Util::addScript(Application::APP_ID, 'calendar-sync-button');
	}
}

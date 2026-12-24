/**
 * SPDX-FileCopyrightText: 2026 Nextcloud GmbH and Nextcloud contributors
 * SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * Patched for reliable background OS notifications (Android PWA + Desktop):
 * always forward push events to open clients AND still display a system
 * notification whenever no Nextcloud window is actively focused/visible.
 */

'use strict'

function showBgNotification(content) {
	const [title, ...msg] = content.subject.split('\n')
	const options = {
		body: msg.join('\n'),
		tag: 'nid' + content.nid,
		data: {
			link: content.link,
		},
	}
	return self.registration.showNotification(title, options)
}

function closeBgNotifications(content) {
	let tags = [undefined]
	if (content.delete) {
		tags = ['nid' + content.nid]
	} else if (content['delete-multiple']) {
		tags = content.nids.map((nid) => 'nid' + nid)
	}
	return Promise.all(tags.map((tag) => self.registration.getNotifications({ tag })
		.then((notifications) => notifications.forEach((notification) => notification.close()))))
}

function silentNotification() {
	const tag = 'silent'
	const options = {
		silent: true,
		tag,
		body: 'This site has been updated from the background',
	}
	return self.registration.pushManager.getSubscription().then((sub) => {
		if (sub && sub.options && sub.options.userVisibleOnly) {
			return self.registration.showNotification(location.host, options)
		}
	})
}

self.addEventListener('push', function(event) {
	console.info('Received push message')

	if (event.data) {
		const content = event.data.json()
		event.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true })
			.then((clientList) => {
				for (const client of clientList) {
					client.postMessage({ type: 'push', content })
				}
				const hasFocusedClient = clientList.some((c) => c.focused && c.visibilityState === 'visible')
				if (content.subject) {
					if (!hasFocusedClient) {
						return showBgNotification(content)
					}
					return undefined
				} else if (content.delete || content['delete-multiple'] || content['delete-all']) {
					return closeBgNotifications(content).then(() => (!hasFocusedClient ? silentNotification() : undefined))
				} else if (!hasFocusedClient) {
					return silentNotification()
				}
			})
			.catch((err) => {
				console.error("Couldn't send message: ", err)
				return silentNotification()
			}))
	} else {
		event.waitUntil(silentNotification())
	}
})

function sameOriginUrl(link) {
	if (!link) {
		return null
	}
	try {
		const url = new URL(link, self.location.origin)
		return url.origin === self.location.origin ? url.href : null
	} catch {
		return null
	}
}

self.addEventListener('notificationclick', function(event) {
	event.notification.close()
	const link = sameOriginUrl(event.notification.data && event.notification.data.link)
	if (!link) {
		event.waitUntil(self.clients.matchAll({ type: 'window' }).then((clientList) => {
			for (const client of clientList) {
				if (client.url.startsWith(self.location.origin)) {
					return client.focus()
				}
			}
		}))
		return
	}
	event.waitUntil(self.clients.openWindow(link))
})

self.addEventListener('pushsubscriptionchange', function(event) {
	console.log('Push Subscription Change', event)
	event.waitUntil(self.clients.matchAll()
		.then((clientList) => {
			const client = clientList[0]
			if (client !== undefined) {
				client.postMessage({ type: 'pushEndpoint' })
			}
		})
		.catch((err) => {
			console.error("Couldn't send message: ", err)
		}))
})

self.addEventListener('registration', function() {
	console.log('Registered')
})

self.addEventListener('install', function(event) {
	console.log('Installed')
	event.waitUntil(self.skipWaiting())
})

self.addEventListener('activate', function(event) {
	console.log('Activated')
	event.waitUntil(self.clients.claim())
})

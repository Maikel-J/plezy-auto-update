#!/usr/bin/env python3
"""Apply the proposed legacy migration window to the exact prior release source."""
from pathlib import Path


def replace(path, old, new):
    f = Path(path)
    before = f.read_text()
    if before.count(old) != 1:
        raise ValueError(f"Unexpected patch anchor in {path}: {old!r}")
    f.write_text(before.replace(old, new, 1))


def prepare():
    replace("pubspec.yaml", "version: 2.25.0+158", "version: 2.25.1+159")
    settings = "lib/screens/settings/settings_screen.dart"
    main = "lib/screens/main_screen.dart"
    for path, prefix in [(settings, "../../"), (main, "../")]:
        line = f"import '{prefix}utils/update_dialog.dart';"
        replace(path, line, f"import '{prefix}utils/legacy_migration_notice.dart';\n" + line)

    replace(settings, "          showAppSnackBar(context, t.update.latestVersion);",
            """          if (legacyMigrationNoticeEnabled) {
            await showLegacyMigrationNotice(context);
          } else {
            showAppSnackBar(context, t.update.latestVersion);
          }""")
    replace(settings, "        showErrorSnackBar(context, t.update.checkFailed);",
            """        if (legacyMigrationNoticeEnabled) {
          await showLegacyMigrationNotice(context);
        } else {
          showErrorSnackBar(context, t.update.checkFailed);
        }""")

    anchor = "    if (!settingsService.read(SettingsService.autoCheckUpdatesOnStartup)) return;"
    replace(main, anchor, anchor + """

    if (!mounted) return;
    if (legacyMigrationNoticeEnabled && settingsService.prefs.getBool(legacyMigrationNoticeSeenKey) != true) {
      if (await showLegacyMigrationNotice(context) == true) {
        await settingsService.prefs.setBool(legacyMigrationNoticeSeenKey, true);
      }
      if (!mounted) return;
    }""")

    Path("lib/utils/legacy_migration_notice.dart").write_text(DIALOG)
    Path("test/widgets/legacy_migration_notice_test.dart").write_text(TEST)


DIALOG = """import 'dart:io' show Platform;

import 'package:flutter/material.dart';
import 'package:url_launcher/url_launcher.dart';

import '../i18n/strings.g.dart';
import '../widgets/dialog_action_button.dart';
import 'dialogs.dart';

const legacyMigrationNoticeSeenKey = 'legacy_migration_notice_acknowledged_v1';
const _noticeFlag = bool.fromEnvironment('ENABLE_LEGACY_MIGRATION_NOTICE');

bool get legacyMigrationNoticeEnabled => Platform.isAndroid && _noticeFlag;

// This is a fixed, maintainer-supplied guide, never a URL or message received
// from release metadata. No destination is enabled in rehearsal builds.
Uri? legacyMigrationGuide(String value) {
  final uri = Uri.tryParse(value);
  if (uri == null ||
      uri.scheme != 'https' ||
      uri.authority != 'github.com' ||
      uri.hasQuery ||
      uri.hasFragment ||
      !RegExp(r'^/Maikel-J/[A-Za-z0-9_.-]+/releases$').hasMatch(uri.path)) {
    return null;
  }
  final name = uri.pathSegments[1].toLowerCase();
  if (name == 'plezy-auto-update' || name == '.' || name == '..') return null;
  return uri;
}

Future<bool?> showLegacyMigrationNotice(BuildContext context) => showScopedDialog<bool>(
  context: context,
  barrierDismissible: false,
  builder: (_) => LegacyMigrationNoticeDialog(
    dutch: LocaleSettings.currentLocale == AppLocale.nl,
    guide: legacyMigrationGuide(const String.fromEnvironment('LEGACY_MIGRATION_GUIDE')),
  ),
);

class LegacyMigrationNoticeDialog extends StatelessWidget {
  const LegacyMigrationNoticeDialog({super.key, required this.dutch, this.guide});

  final bool dutch;
  final Uri? guide;

  @override
  Widget build(BuildContext context) {
    final guideUri = guide;
    return AlertDialog(
      title: const Text('Updates'),
      content: SingleChildScrollView(
        child: Text(dutch
            ? 'De opvolger wordt een aparte Android-app. Je kunt deze app blijven gebruiken. '
              'Installeer de nieuwe app naast deze en meld je opnieuw aan. Offline downloads gaan niet mee.'
            : 'The successor is a separate Android app. You can keep using this app. '
              'Install the new app alongside this one and sign in again. Offline downloads do not carry over.'),
      ),
      actions: [
        if (guideUri != null)
          DialogActionButton(
            label: dutch ? 'Installatie-instructies' : 'Installation guide',
            onPressed: () async {
              if (await launchUrl(guideUri, mode: LaunchMode.externalApplication)) return;
              if (!context.mounted) return;
              ScaffoldMessenger.maybeOf(context)?.showSnackBar(SnackBar(
                content: Text(dutch ? 'De link kon niet worden geopend.' : 'Could not open the guide.'),
              ));
            },
          ),
        DialogActionButton(
          label: dutch ? 'Sluiten' : 'Close',
          onPressed: () => Navigator.pop(context, true),
          isPrimary: true,
        ),
      ],
    );
  }
}
"""

TEST = """import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:plezy/utils/legacy_migration_notice.dart';

void main() {
  test('only the intended owner release-guide URL can be enabled', () {
    expect(legacyMigrationGuide('https://github.com/Maikel-J/sample-project/releases'), isNotNull);
    for (final url in [
      '',
      'http://github.com/Maikel-J/sample-project/releases',
      'https://github.com@elsewhere.example/Maikel-J/sample-project/releases',
      'https://github.com/Maikel-J/plezy-auto-update/releases',
      'https://github.com/Maikel-J/sample-project/releases/download/v1/app.apk',
      'https://github.com/Maikel-J/sample-project/releases?external=true',
      'https://github.com/other/sample-project/releases',
    ]) {
      expect(legacyMigrationGuide(url), isNull, reason: url);
    }
  });

  for (final dutch in [false, true]) {
    testWidgets('notice has a separate-install explanation and no download action (Dutch: $dutch)', (tester) async {
      await tester.pumpWidget(MaterialApp(home: Scaffold(body: Builder(builder: (context) {
        return TextButton(onPressed: () => showDialog<bool>(
          context: context,
          builder: (_) => LegacyMigrationNoticeDialog(dutch: dutch),
        ), child: const Text('Show'));
      }))));
      await tester.tap(find.text('Show'));
      await tester.pumpAndSettle();
      expect(find.text('Updates'), findsOneWidget);
      expect(find.textContaining(dutch ? 'aparte Android-app' : 'separate Android app'), findsOneWidget);
      expect(find.text(dutch ? 'Installatie-instructies' : 'Installation guide'), findsNothing);
      await tester.tap(find.text(dutch ? 'Sluiten' : 'Close'));
      await tester.pumpAndSettle();
      expect(find.byType(LegacyMigrationNoticeDialog), findsNothing);
    }));
  }
}
"""


if __name__ == "__main__":
    prepare()

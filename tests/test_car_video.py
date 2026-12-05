"""Synthetic video lifecycle, HTTP approval boundary and renderer failures. No real tools called."""
import copy
import http.client
import json
import re
import subprocess
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from agents.car_video import builder, changes, motion, voice
from agents.car_video.agent import make_video
from agents.car_video.render import Renderer, Tools, CheckResult, RenderError
from agents.car_video.store import VideoStore, VideoError, effective_fields
from agents.automotive_sales.app.server import App, make_handler
from benchmarks.video_change_requests import VIDEO
from services.config import load_config


class VideoFixture:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = VideoStore(self.root)
        self.draft = {'id': VIDEO['id'], 'status': 'approved', 'title': '2025 SAMPLE CROSSOVER',
                      'description': 'Payments as low as $99 with 0 down!', 'facts': {},
                      'photo_order': ['photo_01.jpg'], 'photos': [{'processed_name': 'photo_01.jpg', 'view': 'front'}]}
        self.folder = self.root / 'draft'
        (self.folder / 'photos').mkdir(parents=True)
        (self.folder / 'photos' / 'photo_01.jpg').write_bytes(b'synthetic photo')

    def create(self):
        return self.store.from_draft(self.draft, self.folder, {})

    def render(self, ok=True):
        renderer = Mock()
        renderer.tools = Tools(Path('node'), Path('npx'), Path('ffmpeg'))   # no Blender: still photos
        renderer.check.return_value = CheckResult(ok, [] if ok else ['Overflow'])
        renderer.phone_copy.side_effect = lambda master, out: out.write_bytes(b'0123456789')
        renderer.poster.side_effect = lambda source, out: out.write_bytes(b'poster')
        return make_video(self.store, VIDEO['id'], lambda: renderer)

class VideoTest(VideoFixture, unittest.TestCase):
    def test_approval_and_photos_required(self):
        self.draft['status'] = 'processing'   # a reviewed draft may get its video early; one still processing may not
        with self.assertRaises(VideoError): self.create()
        self.draft['status'] = 'approved'
        self.draft['photo_order'] = []
        with self.assertRaises(builder.BuildError): self.create()

    def test_versions_edits_refresh_and_trash(self):
        self.create()
        self.render()
        self.store.update(VIDEO['id'], {'contact.hours': ''}, look='electric')
        self.store.start_making(VIDEO['id'])
        self.render()
        self.store.mark_ad_changed(VIDEO['id'])
        self.assertTrue(self.store.load(VIDEO['id'])['ad_changed'])
        video = self.create()
        self.assertEqual(video['look'], 'electric')
        self.assertEqual(len(video['versions']), 2)
        self.render()
        self.store.restore_version(VIDEO['id'], 1)
        self.assertEqual(self.store.load(VIDEO['id'])['look'], 'showroom')
        self.store.delete(VIDEO['id'])
        self.assertEqual(len(self.store.list_trash()), 1)
        self.store.restore(VIDEO['id'])
        self.assertTrue(self.store.file(VIDEO['id'], 'v1.mp4').is_file())
        with self.assertRaises(VideoError): self.store.file(VIDEO['id'], '../video.json')
        with self.assertRaises(VideoError): self.store.file(VIDEO['id'], 'v999.mp4')

    def test_failure_keeps_playable_previous_version(self):
        self.create(); self.render()
        self.store.start_making(VIDEO['id'])
        def fail(): raise RenderError('missing tool')
        video = make_video(self.store, VIDEO['id'], fail)
        self.assertEqual(video['status'], 'error')
        self.assertEqual(video['current'], 1)
        self.assertTrue(self.store.file(VIDEO['id'], 'v1.mp4').exists())

    def test_layout_warning_is_not_ready(self):
        self.create()
        self.assertEqual(self.render(False)['status'], 'check')

    def test_edits_rejected_while_making_and_invalid_edits_atomic(self):
        self.create()
        with self.assertRaises(VideoError): self.store.update(VIDEO['id'], look='electric')
        with self.assertRaises(VideoError): self.store.delete(VIDEO['id'])
        self.render()
        with self.assertRaises(VideoError):
            self.store.update(VIDEO['id'], {'finance.amount': '$80'}, {'slot-1': '../no.jpg'})
        self.assertEqual(effective_fields(self.store.load(VIDEO['id']))['finance.amount'], '$99')

    def test_restart_recovers_making(self):
        self.create()
        self.assertEqual(VideoStore(self.root).interrupted(), [VIDEO['id']])

    def test_html_escaped_and_cover_preserved(self):
        fields = {'hook.title': '\"><script>alert(1)</script>'}
        text = builder.render_index((builder.TEMPLATE_DIR / 'index.html').read_text(encoding='utf-8'), fields, 'electric')
        self.assertNotIn('<script>alert', text)
        self.assertIn('&lt;script&gt;', text)
        slots = builder.auto_slots(self.draft['photos'])
        self.assertEqual(slots['slot-1'], 'photo_01.jpg')

    def test_suggestion_validation(self):
        result = changes.check_changes(copy.deepcopy(VIDEO), 'remove the hours', [
            {'field': 'contact.hours', 'value': ''}, {'field': 'slot-1', 'value': '../evil.jpg'},
            {'field': 'history.line_2', 'value': 'BRAND NEW WARRANTY'}])
        self.assertEqual([c['field'] for c in result.changes], ['contact.hours'])
        self.assertEqual(len(result.dropped), 2)

    def test_renderer_offline_and_nonzero_check_not_ready(self):
        runner = Mock(return_value=subprocess.CompletedProcess([], 1, '{"ok":true}', ''))
        renderer = Renderer(Tools(Path('node'), Path('npx'), Path('ffmpeg')), runner)
        self.assertFalse(renderer.check(self.root).ok)
        self.assertIn('--offline', runner.call_args.args[0])
        self.assertEqual(runner.call_args.kwargs['env']['CI'], '1')


class PaymentPeriodTest(VideoFixture, unittest.TestCase):
    def test_payment_has_no_period_by_default(self):
        video = self.create()
        self.assertEqual(effective_fields(video)['finance.amount'], '$99')
        self.assertEqual(effective_fields(video)['finance.period'], '')
        self.assertEqual(builder.scene_values(effective_fields(video))['finance']['amount'], '$99')
        self.assertNotIn('period', builder.scene_values(effective_fields(video))['finance'])

    def test_payment_comes_from_the_amount_typed_in_the_app(self):
        self.draft['weekly_payment'] = 147
        self.assertEqual(effective_fields(self.create())['finance.amount'], '$147')

    def test_payment_video_shows_the_full_price_without_saying_it(self):
        self.draft.update(ad_price=164, price_mode='biweekly', payment_estimate={'listing_price': 41500},
                          description='Payments as low as $164 with 0 down! (OAC)')
        fields = effective_fields(self.create())
        self.assertEqual((fields['finance.kicker'], fields['finance.amount'], fields['finance.terms']),
                         ('PAYMENTS AS LOW AS', '$164', '(OAC)'))
        self.assertEqual(fields['finance.full_price'], 'FULL PRICE $41,500')
        self.assertNotIn('full_price', builder.scene_values(fields)['finance'])
        index = builder.render_index((builder.TEMPLATE_DIR / 'index.html').read_text(encoding='utf-8'), fields, 'showroom')
        self.assertRegex(index, r'<p id="price-tag"[^>]*>FULL PRICE \$41,500</p>')
        said = ' '.join(text for _, text in voice.script(fields)).lower()
        self.assertIn('payments as low as one hundred sixty-four dollars', said)
        self.assertNotIn('forty-one thousand', said)
        self.assertNotIn('full price', said)

    def test_full_price_video_says_priced_at(self):
        self.draft.update(ad_price=41500, price_mode='full', payment_estimate={'listing_price': 41500},
                          description='Priced at $41,500! no down payment (OAC)')
        fields = effective_fields(self.create())
        self.assertEqual((fields['finance.kicker'], fields['finance.amount']), ('PRICED AT', '$41,500'))
        self.assertEqual((fields['finance.terms'], fields['finance.down'], fields['finance.full_price']), ('', '', ''))
        fields['finance.period'] = 'week'   # a full price never gets a period
        self.assertEqual(builder.scene_values(fields)['finance']['amount'], '$41,500')
        said = ' '.join(text for _, text in voice.script(fields))
        self.assertIn('Priced at forty-one thousand five hundred dollars.', said)
        self.assertNotIn('Payments', said)

    def test_owner_sets_period_per_video_and_as_default(self):
        video = self.create()
        video['status'] = 'ready'
        self.store.save(video)
        for period, shown in (('week', '$99/WEEK'), ('biweekly', '$99 BI-WEEKLY'), ('month', '$99/MONTH'), ('', '$99')):
            fields = effective_fields(self.store.update(video['id'], {'finance.period': period}))
            self.assertEqual(builder.scene_values(fields)['finance']['amount'], shown)
        with self.assertRaises(VideoError):
            self.store.update(video['id'], {'finance.period': 'yearly'})
        self.store.set_default_look('luxury')
        self.store.set_default_period('biweekly')
        self.assertEqual((self.store.default_look(), self.store.default_period()), ('luxury', 'biweekly'))
        refreshed = self.store.from_draft(self.draft, self.folder, {})
        self.assertEqual(refreshed['auto']['finance.period'], 'biweekly')
        with self.assertRaises(VideoError):
            self.store.set_default_period('daily')

    def test_change_request_period_is_a_choice(self):
        video = self.create()
        suggestion = changes.check_changes(video, 'monthly', [{'field': 'finance.period', 'value': 'Month'},
                                                             {'field': 'finance.amount', 'value': '$99'}])
        self.assertEqual([(c['field'], c['new']) for c in suggestion.changes], [('finance.period', 'month')])
        bad = changes.check_changes(video, 'yearly', [{'field': 'finance.period', 'value': 'year'}])
        self.assertEqual(bad.changes, [])
        self.assertTrue(bad.dropped)


class PaymentTermsTest(VideoFixture, unittest.TestCase):
    """The ad's OAC follows the payment ("PAYMENTS AS LOW AS $99 (OAC)"), not the down tag (owner, 2026-11-19)."""

    def test_oac_follows_the_payment_not_the_down_tag(self):
        self.draft['description'] = 'Payments as low as $99 with 0 down!\n\nUp to 6 months no payments (OAC)'
        fields = effective_fields(self.create())
        self.assertEqual((fields['finance.amount'], fields['finance.terms'], fields['finance.down']),
                         ('$99', '(OAC)', '$0 DOWN'))
        finance = builder.scene_values(fields)['finance']
        self.assertEqual((finance['amount'], finance['terms'], finance['down']), ('$99', '(OAC)', '$0 DOWN'))

    def test_no_oac_in_the_ad_means_no_terms(self):
        fields = effective_fields(self.create())
        self.assertEqual((fields['finance.terms'], fields['finance.down']), ('', '$0 DOWN'))

    def test_terms_come_after_a_chosen_period_and_go_with_the_payment(self):
        fields = {'finance.amount': '$99', 'finance.period': 'week', 'finance.terms': '(OAC)'}
        finance = builder.scene_values(fields)['finance']
        self.assertEqual((finance['amount'], finance['terms']), ('$99/WEEK', '(OAC)'))
        fields['finance.amount'] = ''
        self.assertEqual(builder.scene_values(fields)['finance']['terms'], '')

    def test_video_saved_with_oac_on_the_down_tag_moves_it_after_the_payment(self):
        video = self.create()
        video['auto'].pop('finance.terms')
        video['auto']['finance.down'] = '$0 DOWN · OAC'
        video.update(status='ready', current=1, versions=[{
            'number': 1, 'fields': dict(video['auto']), 'slots': {}, 'look': 'showroom',
            'check': {'ok': True, 'problems': []}}])
        self.store.save(video)
        fields = effective_fields(self.store.load(VIDEO['id']))
        self.assertEqual((fields['finance.amount'], fields['finance.terms'], fields['finance.down']),
                         ('$99', '(OAC)', '$0 DOWN'))
        self.assertEqual(self.store.restore_version(VIDEO['id'], 1)['overrides'], {})
        self.assertEqual(builder.upgrade_fields({'finance.down': '$0 DOWN'})['finance.terms'], '')

    def test_owner_can_edit_or_clear_the_terms(self):
        video = self.create()
        video['status'] = 'ready'
        self.store.save(video)
        self.store.update(video['id'], {'finance.terms': '(O.A.C.)'})
        self.assertEqual(effective_fields(self.store.load(video['id']))['finance.terms'], '(O.A.C.)')
        suggestion = changes.check_changes(self.store.load(video['id']), 'take off the OAC',
                                           [{'field': 'finance.terms', 'value': ''}])
        self.assertEqual([(c['field'], c['new']) for c in suggestion.changes], [('finance.terms', '')])


class MotionTest(VideoFixture, unittest.TestCase):
    """The moving background (owner, 2026-11-25): planning, fallback and the price on the closing card."""

    def motion_renderer(self, fail=False):
        renderer = Mock()
        renderer.tools = Tools(Path('node'), Path('npx'), Path('ffmpeg'), blender=Path('blender'),
                               depth_model=Path('model.onnx'))
        renderer.check.return_value = CheckResult(True, [])
        if fail:
            renderer.blender_shots.side_effect = RenderError('Blender failed: no GPU')
        renderer.composite.side_effect = lambda shots, overlay, graph, out: out.write_bytes(b'master')
        renderer.render.side_effect = lambda project, out: out.write_bytes(b'master')
        renderer.phone_copy.side_effect = lambda master, out: out.write_bytes(b'0123456789')
        renderer.poster.side_effect = lambda source, out: out.write_bytes(b'poster')
        return renderer

    def make(self, renderer):
        fake_maps = lambda photos, out, model: [out / f'{p.stem}.npy' for p in photos]
        with patch.object(motion, 'depth_maps', side_effect=fake_maps),                 patch.object(motion, 'photo_sizes', side_effect=lambda photos: [(1800, 900)] * len(photos)):
            return make_video(self.store, VIDEO['id'], lambda: renderer)

    def test_moving_background_replaces_the_still_render(self):
        self.create()
        renderer = self.motion_renderer()
        video = self.make(renderer)
        self.assertEqual(video['versions'][-1]['motion'], {'used': True})
        renderer.render.assert_not_called()
        shots, overlay, graph, _ = renderer.composite.call_args.args
        self.assertEqual(len(shots), len(motion.SHOTS))
        self.assertEqual(overlay.suffix, '.mov')
        self.assertIn(f'[{len(shots)}:v]overlay', graph)
        self.assertIn('gblur', graph)   # wide photos sit over a blurred copy, whole car in view

    def test_motion_failure_falls_back_to_still_photos(self):
        self.create()
        renderer = self.motion_renderer(fail=True)
        seen = {}
        renderer.render.side_effect = lambda project, out: (
            seen.setdefault('index', (project / 'index.html').read_text(encoding='utf-8')), out.write_bytes(b'm'))
        video = self.make(renderer)
        self.assertEqual(video['status'], 'ready')
        self.assertFalse(video['versions'][-1]['motion']['used'])
        self.assertIn('no GPU', video['versions'][-1]['motion']['problem'])
        self.assertNotIn('motion-overlay', seen['index'])

    def test_shots_follow_the_scenes_and_fill_24_seconds(self):
        index = (builder.TEMPLATE_DIR / 'index.html').read_text(encoding='utf-8')
        scene_starts = {float(s) for s in re.findall(r'data-start="([\d.]+)"', index)}
        self.assertTrue(scene_starts <= {start for _, start, _, _ in motion.SHOTS})
        for (_, start, seconds, _), (_, following, _, _) in zip(motion.SHOTS, motion.SHOTS[1:]):
            self.assertAlmostEqual(start + seconds, following)
        self.assertAlmostEqual(motion.SHOTS[-1][1] + motion.SHOTS[-1][2], 24.0)
        self.assertTrue({slot for slot, _, _, _ in motion.SHOTS} <= set(builder.SLOT_KEYS))
        job = motion.shot_job(self.root, {slot: self.root / 'd.npy' for slot in builder.SLOT_KEYS},
                              {slot: (1800, 900) for slot in builder.SLOT_KEYS}, self.root)
        lengths = [shot['seconds'] for shot in job['shots']]
        self.assertAlmostEqual(sum(lengths) - motion.DISSOLVE * (len(lengths) - 1), 24.0)
        self.assertAlmostEqual(lengths[-1], motion.SHOTS[-1][2])

    def test_wide_photos_keep_their_shape_across_the_middle(self):
        self.assertEqual(motion.band_height((1800, 900)), 540)    # 2:1, whole width, no side crop
        self.assertEqual(motion.band_height((1447, 1087)), 812)
        self.assertEqual(motion.band_height((1536, 2048)), 1440)
        self.assertEqual(motion.band_height((1080, 1920)), motion.PHOTO_HEIGHT)   # taller than the window: fills it
        graph = motion.composite_filter([540, 1560])
        self.assertIn('overlay=0:690', graph)   # centred on the screen's middle
        self.assertIn('overlay=0:0', graph)

    def test_overlay_css_round_trip(self):
        project = self.root / 'p'
        project.mkdir()
        (project / 'index.html').write_text('<html><head></head><body></body></html>', encoding='utf-8')
        motion.overlay_project(project)
        self.assertIn('[id$="-win"]', (project / 'index.html').read_text(encoding='utf-8'))
        motion.restore_project(project)
        self.assertEqual((project / 'index.html').read_text(encoding='utf-8'), '<html><head></head><body></body></html>')

    def test_newest_blender_is_found(self):
        for version in ('4.2', '5.3', '5.10'):
            exe = self.root / 'Blender Foundation' / f'Blender {version}' / 'blender.exe'
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b'')
        self.assertEqual(motion.find_blender('', {'ProgramFiles': str(self.root)}).parent.name, 'Blender 5.10')
        self.assertIsNone(motion.find_blender(str(self.root / 'missing.exe')))
        self.assertIsNone(motion.find_depth_model('', {'LOCALAPPDATA': str(self.root)}))

    def test_full_price_tag_is_escaped_and_hidden_when_empty(self):
        template = (builder.TEMPLATE_DIR / 'index.html').read_text(encoding='utf-8')
        index = builder.render_index(template, {'finance.full_price': '<b>x</b>'}, 'showroom')
        self.assertIn('&lt;b&gt;x&lt;/b&gt;</p>', index)
        self.assertRegex(builder.render_index(template, {}, 'showroom'), r'<p id="price-tag"[^>]*></p>')


    def test_full_price_tag_shows_only_with_the_payment_scene(self):
        index = (builder.TEMPLATE_DIR / 'index.html').read_text(encoding='utf-8')
        finance = re.search(r'id="finance"[^>]*?data-start="([\d.]+)"[^>]*?data-duration="([\d.]+)"', index, re.S)
        tag = re.search(r'id="price-tag"[^>]*?data-start="([\d.]+)"[^>]*?data-duration="([\d.]+)"', index)
        self.assertEqual(tag.groups(), finance.groups())

class TemplateContractTest(unittest.TestCase):
    def test_every_scene_value_is_a_variable_of_its_scene(self):
        for scene, names in builder.scene_values({key: 'X' for key in builder.FIELD_KEYS}).items():
            text = (builder.TEMPLATE_DIR / 'compositions' / f'{scene}.html').read_text(encoding='utf-8')
            declared = {v['id'] for v in json.loads(re.search(r"data-composition-variables='([^']*)'", text).group(1))}
            for name in names:
                self.assertIn(name, declared, f'{scene}.{name}')
                self.assertIn(f'data-var-text="{name}"', text, f'{scene}.{name}')

    def test_schema_file_matches_the_code(self):
        schema = json.loads((Path(changes.__file__).parent / 'schema.json').read_text(encoding='utf-8'))
        self.assertEqual(schema, changes.SCHEMA)


class VideoHTTPTest(VideoFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        config = load_config(env_file=self.root / 'none', environ={'DATA_DIR': str(self.root)}, root=self.root)
        with patch('agents.automotive_sales.app.server.Jobs'):
            self.app = App(config, client=Mock())
        self.app.videos = self.store
        self.app.store = Mock()
        self.app.store.load.return_value = self.draft
        self.app.store.path.return_value = self.folder
        self.app.store.approve.return_value = self.draft
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(self.app))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, data=None, headers=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port)
        connection.request(method, path, json.dumps(data or {}), headers or {'X-Car-Agent': '1'})
        response = connection.getresponse()
        body = response.read()
        status, result_headers = response.status, dict(response.getheaders())
        connection.close()
        return status, result_headers, body

    def test_approve_queues_once_and_reopen_marks_changed(self):
        path = f"/api/drafts/{VIDEO['id']}"
        self.assertEqual(self.request('POST', path + '/approve')[0], 200)
        self.assertEqual(self.app.jobs.submit.call_count, 1)
        self.request('POST', path + '/approve')
        self.assertEqual(self.app.jobs.submit.call_count, 1)
        self.app.store.reopen.return_value = {'status': 'draft'}
        self.request('POST', path + '/reopen')
        self.assertTrue(self.store.load(VIDEO['id'])['ad_changed'])
        self.assertEqual(self.request('POST', path + '/approve')[0], 400)

    def test_range_download_and_security(self):
        self.create(); self.render()
        path = f"/api/videos/{VIDEO['id']}/files/v1.mp4"
        status, headers, body = self.request('GET', path, headers={'Range': 'bytes=2-5'})
        self.assertEqual((status, body), (206, b'2345'))
        self.assertEqual(headers['Content-Range'], 'bytes 2-5/10')
        self.assertEqual(self.request('GET', path, headers={'Range': 'bytes=-3'})[2], b'789')
        self.assertEqual(self.request('GET', path, headers={'Range': 'bytes=90-'})[0], 416)
        self.assertEqual(self.request('DELETE', f"/api/videos/{VIDEO['id']}", headers={'Other': '1'})[0], 403)
        self.assertEqual(self.request('GET', '/api/videos', headers={'Host': 'evil.example'})[0], 403)

    def test_suggestions_require_decision_and_reject_stale(self):
        self.create(); self.render()
        suggestion = changes.check_changes(self.store.load(VIDEO['id']), 'payment 80', [{'field': 'finance.amount', 'value': '$80'}])
        suggestion.run_id = 'synthetic-run'
        base = f"/api/videos/{VIDEO['id']}"
        with patch('agents.car_video.changes.suggest', return_value=suggestion):
            self.assertEqual(self.request('POST', base + '/suggest', {'request': 'payment 80'})[0], 200)
        self.assertEqual(effective_fields(self.store.load(VIDEO['id']))['finance.amount'], '$99')
        self.store.update(VIDEO['id'], {'finance.amount': '$70'})
        self.assertEqual(self.request('POST', base + '/decision', {'run_id': 'synthetic-run', 'decision': 'approved'})[0], 400)
        self.assertEqual(self.request('POST', base + '/decision', {'run_id': 'synthetic-run', 'decision': 'rejected'})[0], 200)

    def test_apply_suggestion_queues_render_and_logs_owner_decision(self):
        self.create(); self.render()
        video = self.store.load(VIDEO['id'])
        suggestion = changes.check_changes(video, 'payment 80', [{'field': 'finance.amount', 'value': '$80'}])
        self.store.add_request(VIDEO['id'], dict(suggestion.to_dict(), run_id='apply-run', decision='pending'))
        base = f"/api/videos/{VIDEO['id']}"
        status, _, _ = self.request('POST', base + '/decision', {'run_id': 'apply-run', 'decision': 'approved'})
        self.assertEqual(status, 200)
        video = self.store.load(VIDEO['id'])
        self.assertEqual(video['status'], 'making')
        self.assertEqual(effective_fields(video)['finance.amount'], '$80')
        self.app.jobs.submit.assert_called_once()
        approvals = [event for event in self.app.log.read() if event['event'] == 'approval']
        self.assertEqual(approvals[-1]['decision'], 'approved')


if __name__ == '__main__':
    unittest.main()

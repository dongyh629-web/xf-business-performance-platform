from __future__ import annotations

import unittest
import time
from threading import Event
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

from app.cost_snapshots import CostSnapshot, CostSnapshotRegistry, CostSnapshotRegistryEntry
from app.credit_notes import CreditSnapshot, build_credit_snapshot_registry
from app import google_drive
from app.google_drive import DriveLoadItemStatus, DriveLoadStatus, DriveUserError


class _FakeCacheData:
    def clear(self) -> None:
        return None


class SalesParseIsolationTests(unittest.TestCase):
    def test_partial_sales_import_does_not_publish_or_cache_sales(self) -> None:
        candidates = [
            google_drive.DriveFileCandidate(
                google_drive.DriveFileMetadata(str(index), f"sales-{index}.xlsx", None),
                None, None, None, "",
            )
            for index in range(2)
        ]
        old = pd.DataFrame({"Sales Amount": [1.0]})
        state = {"clean_data": old}
        imported = google_drive.ImportResult(pd.DataFrame(), pd.DataFrame(), {}, "", {})
        with patch.object(google_drive, "_get_streamlit", return_value=SimpleNamespace(session_state=state)), patch.object(
            google_drive, "list_drive_excel_candidates_from_folders", return_value=candidates
        ), patch.object(google_drive, "_read_cache_metadata", return_value={}), patch.object(
            google_drive, "CACHE_SALES_PATH", SimpleNamespace(exists=lambda: False)
        ), patch.object(google_drive, "download_drive_file", return_value=BytesIO()), patch.object(
            google_drive, "_run_blocking_stage", side_effect=[imported, ValueError("invalid workbook")]
        ), patch.object(google_drive, "_validate_sales_result"), patch.object(google_drive, "_write_sales_cache") as write:
            with self.assertRaisesRegex(DriveUserError, "invalid workbook"):
                google_drive._load_sales_file(None, SimpleNamespace(folder_id="root"), True)
        self.assertIs(old, state["clean_data"])
        write.assert_not_called()

    def test_timed_out_worker_blocks_overlapping_sales_parse(self) -> None:
        started = Event()
        release = Event()

        def parse():
            started.set()
            release.wait(3)

        try:
            with self.assertRaises(google_drive._StageTimeout):
                google_drive._run_with_thread_timeout("sales_parse", 0.1, parse)
            self.assertTrue(started.is_set())
            with self.assertRaises(DriveUserError):
                google_drive._run_with_thread_timeout("sales_parse", 1, lambda: self.fail("overlapping parse"))
        finally:
            release.set()
            self.assertTrue(google_drive._sales_parse_lock.acquire(timeout=3))
            google_drive._sales_parse_lock.release()


class _FakeStreamlit:
    def __init__(self) -> None:
        self.session_state: dict = {}
        self.cache_data = _FakeCacheData()
        self.button_clicks: dict[str, bool] = {}
        self.button_calls: list[dict[str, object]] = []
        self.messages: list[tuple[str, str]] = []
        self.rerun_called = False

    def warning(self, message: str) -> None:
        self.messages.append(("warning", message))

    def markdown(self, message: str) -> None:
        self.messages.append(("markdown", message))

    def caption(self, message: str) -> None:
        self.messages.append(("caption", message))

    def info(self, message: str) -> None:
        self.messages.append(("info", message))

    def success(self, message: str) -> None:
        self.messages.append(("success", message))

    def error(self, message: str) -> None:
        self.messages.append(("error", message))

    def button(self, label: str, **kwargs):
        self.button_calls.append({"label": label, **kwargs})
        if kwargs.get("disabled"):
            return False
        return bool(self.button_clicks.get(str(kwargs.get("key") or label), False))

    def empty(self):
        from unittest.mock import Mock

        return Mock()

    def spinner(self, message: str):
        self.messages.append(("spinner", message))
        return self

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def rerun(self) -> None:
        self.rerun_called = True


def _status(sales_status: str = "loaded") -> DriveLoadStatus:
    return DriveLoadStatus(
        configured=True,
        message="Google Drive 已配置。",
        sales=DriveLoadItemStatus(sales_status, f"sales {sales_status}"),
        targets=DriveLoadItemStatus("using_previous", "目标失败，继续使用旧数据。"),
    )


def _credit_workbook(rows: list[dict]) -> BytesIO:
    output = BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        pd.DataFrame(rows).to_excel(writer, sheet_name="Sheet", index=False, startrow=2)
    output.seek(0)
    return output


class DriveRefreshTransactionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake_st = _FakeStreamlit()
        self.fake_st.session_state.update(
            {
                "clean_data": pd.DataFrame({"Sales Amount": [100.0]}),
                "drive_sales_status": "旧销售",
                "drive_sales_row_count": 1,
                "target_data": pd.DataFrame({"Year": [2026], "Month": [7], "Revised Target": [180693.0]}),
                "drive_target_status": "旧目标",
                "cost_snapshot_registry": "old_registry",
                "cost_snapshots": ["old_cost"],
                "drive_cost_load_status": DriveLoadItemStatus("loaded", "old cost"),
                "drive_cost_status": "旧成本",
                "drive_cost_snapshot_count": 1,
            }
        )
        self.streamlit_patch = patch.object(google_drive, "_get_streamlit", return_value=self.fake_st)
        self.streamlit_patch.start()

    def tearDown(self) -> None:
        self.streamlit_patch.stop()

    def _cost_success(self):
        self.fake_st.session_state["cost_snapshot_registry"] = "new_registry"
        self.fake_st.session_state["cost_snapshots"] = ["new_cost"]
        self.fake_st.session_state["drive_cost_load_status"] = DriveLoadItemStatus("loaded", "new cost")
        self.fake_st.session_state["drive_cost_status"] = "新成本"
        return "new_registry", ["new_cost"]

    def _sales_success(self, force: bool = True):
        self.fake_st.session_state["clean_data"] = pd.DataFrame({"Sales Amount": [200.0]})
        self.fake_st.session_state["drive_sales_status"] = "新销售"
        self.fake_st.session_state["drive_sales_row_count"] = 1
        return _status("loaded")

    def test_refresh_success_updates_sales_and_cost(self) -> None:
        with patch.object(google_drive, "load_drive_cost_snapshots", side_effect=lambda force=True: self._cost_success()), patch.object(
            google_drive, "load_drive_business_files", side_effect=self._sales_success
        ):
            _status_result, message = google_drive.refresh_drive_data_transaction()

        self.assertIn("sales loaded", message)
        self.assertEqual(["new_cost"], self.fake_st.session_state["cost_snapshots"])
        self.assertEqual(200.0, float(self.fake_st.session_state["clean_data"]["Sales Amount"].sum()))

    def test_sales_success_cost_failure_keeps_previous_complete_state(self) -> None:
        with patch.object(google_drive, "load_drive_cost_snapshots", side_effect=DriveUserError("cost missing")), patch.object(
            google_drive, "load_drive_business_files", side_effect=self._sales_success
        ) as sales_loader:
            _status_result, message = google_drive.refresh_drive_data_transaction()

        sales_loader.assert_not_called()
        self.assertIn("继续使用旧数据", message)
        self.assertEqual(["old_cost"], self.fake_st.session_state["cost_snapshots"])
        self.assertEqual(100.0, float(self.fake_st.session_state["clean_data"]["Sales Amount"].sum()))

    def test_sales_failure_cost_success_keeps_previous_complete_state(self) -> None:
        def failed_sales(force: bool = True):
            self.fake_st.session_state["clean_data"] = pd.DataFrame({"Sales Amount": [200.0]})
            return _status("failed")

        with patch.object(google_drive, "load_drive_cost_snapshots", side_effect=lambda force=True: self._cost_success()), patch.object(
            google_drive, "load_drive_business_files", side_effect=failed_sales
        ):
            _status_result, message = google_drive.refresh_drive_data_transaction()

        self.assertIn("继续使用旧数据", message)
        self.assertEqual(["old_cost"], self.fake_st.session_state["cost_snapshots"])
        self.assertEqual(100.0, float(self.fake_st.session_state["clean_data"]["Sales Amount"].sum()))

    def test_sales_and_cost_failure_keeps_previous_complete_state(self) -> None:
        with patch.object(google_drive, "load_drive_cost_snapshots", side_effect=DriveUserError("cost missing")), patch.object(
            google_drive, "load_drive_business_files", return_value=_status("failed")
        ) as sales_loader:
            _status_result, message = google_drive.refresh_drive_data_transaction()

        sales_loader.assert_not_called()
        self.assertIn("继续使用旧数据", message)
        self.assertEqual(["old_cost"], self.fake_st.session_state["cost_snapshots"])
        self.assertEqual(100.0, float(self.fake_st.session_state["clean_data"]["Sales Amount"].sum()))

    def test_cost_coverage_state_is_not_reset_to_empty_after_refresh_failure(self) -> None:
        with patch.object(google_drive, "load_drive_cost_snapshots", side_effect=DriveUserError("cost missing")):
            google_drive.refresh_drive_data_transaction()

        self.assertEqual(["old_cost"], self.fake_st.session_state["cost_snapshots"])
        self.assertEqual(1, self.fake_st.session_state["drive_cost_snapshot_count"])
        self.assertNotEqual(0, len(self.fake_st.session_state["cost_snapshots"]))

    def test_target_failure_keeps_previous_target_data(self) -> None:
        with patch.object(google_drive, "load_drive_cost_snapshots", side_effect=lambda force=True: self._cost_success()), patch.object(
            google_drive, "load_drive_business_files", return_value=_status("loaded")
        ):
            _status_result, message = google_drive.refresh_drive_data_transaction()

        self.assertIn("目标失败", message)
        self.assertEqual(180693.0, float(self.fake_st.session_state["target_data"]["Revised Target"].iloc[0]))

    def test_refresh_transaction_total_timeout_keeps_previous_state(self) -> None:
        with patch.object(google_drive, "load_drive_cost_snapshots", side_effect=lambda force=True: self._cost_success()), patch.object(
            google_drive, "_raise_if_refresh_deadline_expired", side_effect=DriveUserError("timeout")
        ):
            status, message = google_drive.refresh_drive_data_transaction()

        self.assertIsNone(status)
        self.assertIn("继续使用旧数据", message)
        self.assertEqual(["old_cost"], self.fake_st.session_state["cost_snapshots"])
        self.assertEqual(100.0, float(self.fake_st.session_state["clean_data"]["Sales Amount"].sum()))

    def test_stage_timeout_keeps_previous_state(self) -> None:
        with patch.object(google_drive, "load_drive_cost_snapshots", side_effect=lambda force=True: self._cost_success()), patch.object(
            google_drive, "_raise_if_stage_timeout", side_effect=DriveUserError("stage timeout")
        ):
            status, message = google_drive.refresh_drive_data_transaction()

        self.assertIsNone(status)
        self.assertIn("继续使用旧数据", message)
        self.assertEqual(["old_cost"], self.fake_st.session_state["cost_snapshots"])
        self.assertEqual(100.0, float(self.fake_st.session_state["clean_data"]["Sales Amount"].sum()))

    def test_blocking_parse_timeout_raises_user_safe_error(self) -> None:
        started = time.perf_counter()
        with self.assertRaises(DriveUserError):
            google_drive._run_blocking_stage("sales_parse", 0.05, lambda: time.sleep(1))
        self.assertLess(time.perf_counter() - started, 0.8)

    def test_cost_snapshot_summary_uses_version_date(self) -> None:
        entry = CostSnapshotRegistryEntry(
            cost_version_date=pd.Timestamp("2026-07-01"),
            file_name="XF_Product_Cost_2026-07-01.xlsx",
            file_id="cost-file",
            modified_time="2026-07-01T00:00:00Z",
            participates_in_matching=True,
        )
        registry = CostSnapshotRegistry([entry])
        snapshot = CostSnapshot(
            version_date=pd.Timestamp("2026-07-01"),
            file_name=entry.file_name,
            file_id=entry.file_id,
            modified_time=entry.modified_time,
            data=pd.DataFrame({"Product Code": ["A"], "Unit Cost": [1.0]}),
            registry_entry=entry,
        )

        with patch.object(google_drive, "get_drive_config", return_value=SimpleNamespace(folder_id="root")), patch.object(
            google_drive, "get_drive_service", return_value=object()
        ), patch.object(google_drive, "list_drive_cost_snapshot_candidates", return_value=registry), patch.object(
            google_drive, "download_drive_file", return_value=google_drive.BytesIO(b"cost")
        ), patch.object(google_drive, "load_cost_snapshot_from_bytes", return_value=snapshot), patch.object(
            google_drive, "_write_cost_snapshot_cache"
        ):
            _registry, snapshots = google_drive.load_drive_cost_snapshots(force=True)

        self.assertEqual([snapshot], snapshots)
        self.assertEqual("2026-07-01", self.fake_st.session_state["drive_cost_version_dates"])

    def test_credit_snapshot_loader_merges_all_drive_snapshots(self) -> None:
        registry = build_credit_snapshot_registry(
            [
                {"id": "old", "name": "XF_Credit_2026-07-31.xlsx", "modifiedTime": "2026-07-31T00:00:00Z"},
                {"id": "new", "name": "XF_Credit_2026-08-14.xlsx", "modifiedTime": "2026-08-14T00:00:00Z"},
            ]
        )
        content_by_file_id = {
            "old": _credit_workbook(
                [
                    {
                        "Credit Date": "2026-07-15",
                        "Credit Number": "CN-OLD",
                        "Customer": "Customer A",
                        "Product": "Product A",
                        "Quantity": 1,
                        "Sub Total": -10,
                    }
                ]
            ),
            "new": _credit_workbook(
                [
                    {
                        "Credit Date": "2026-08-02",
                        "Credit Number": "CN-NEW",
                        "Customer": "Customer B",
                        "Product": "Product B",
                        "Quantity": 1,
                        "Sub Total": -30,
                    }
                ]
            ),
        }

        def download(_service, file_id: str):
            content_by_file_id[file_id].seek(0)
            return google_drive.BytesIO(content_by_file_id[file_id].getvalue())

        with patch.object(google_drive, "get_drive_config", return_value=SimpleNamespace(folder_id="root")), patch.object(
            google_drive, "get_drive_service", return_value=object()
        ), patch.object(google_drive, "list_drive_credit_snapshot_candidates", return_value=registry), patch.object(
            google_drive, "download_drive_file", side_effect=download
        ), patch.object(
            google_drive, "_write_credit_snapshot_cache"
        ):
            _registry, snapshot = google_drive.load_drive_credit_snapshot(force=True)

        self.assertIsNotNone(snapshot)
        assert snapshot is not None
        self.assertEqual(2, len(snapshot.data))
        self.assertEqual(2, snapshot.quality["Credit Note Count"])
        self.assertEqual(40.0, snapshot.quality["Credit Amount"])
        self.assertEqual({"XF_Credit_2026-07-31.xlsx", "XF_Credit_2026-08-14.xlsx"}, set(snapshot.data["Source File"]))

    def test_legacy_credit_session_without_merge_mode_is_not_reused(self) -> None:
        registry = build_credit_snapshot_registry(
            [{"id": "new", "name": "XF_Credit_2026-08-14.xlsx", "modifiedTime": "2026-08-14T00:00:00Z"}]
        )
        entry = registry.valid_entries()[0]
        legacy_snapshot = CreditSnapshot(
            snapshot_date=entry.snapshot_date,
            file_name=entry.file_name,
            data=pd.DataFrame({"Credit Date": pd.to_datetime(["2026-08-01"]), "Credit Number": ["CN-1"]}),
            quality={"Credit Note Count": 1},
            registry_entry=entry,
        )
        self.fake_st.session_state["credit_snapshot_registry"] = registry
        self.fake_st.session_state["credit_snapshot"] = legacy_snapshot
        self.fake_st.session_state["credit_data"] = legacy_snapshot.data

        with patch.object(google_drive, "_restore_credit_snapshot_cache", return_value=None), patch.object(
            google_drive, "get_drive_service"
        ) as service_factory:
            returned_registry, snapshot = google_drive.load_drive_credit_snapshot(force=False)

        service_factory.assert_not_called()
        self.assertIsNone(snapshot)
        self.assertEqual([], returned_registry.entries)
        self.assertEqual("not_loaded", self.fake_st.session_state["drive_credit_status"])


class DriveStartupLoadingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake_st = _FakeStreamlit()
        self.streamlit_patch = patch.object(google_drive, "_get_streamlit", return_value=self.fake_st)
        self.streamlit_patch.start()

    def tearDown(self) -> None:
        self.streamlit_patch.stop()

    def test_startup_without_cache_does_not_call_drive_sync(self) -> None:
        with patch.object(google_drive, "_restore_any_local_cache", return_value=None), patch.object(
            google_drive, "load_drive_business_files"
        ) as loader:
            status = google_drive.ensure_drive_data_loaded(force=False)

        loader.assert_not_called()
        self.assertEqual("not_loaded", status.sales.status)
        self.assertEqual("not_loaded", status.targets.status)

    def test_startup_with_cache_restores_without_drive_sync(self) -> None:
        cached = _status("cached")
        with patch.object(google_drive, "_restore_any_local_cache", return_value=cached), patch.object(
            google_drive, "load_drive_business_files"
        ) as loader:
            status = google_drive.ensure_drive_data_loaded(force=False)

        loader.assert_not_called()
        self.assertIs(cached, status)

    def test_force_refresh_still_calls_drive_sync(self) -> None:
        with patch.object(google_drive, "load_drive_business_files", return_value=_status("loaded")) as loader:
            status = google_drive.ensure_drive_data_loaded(force=True)

        loader.assert_called_once_with(force=True)
        self.assertEqual("loaded", status.sales.status)

    def test_cost_snapshots_without_cache_do_not_scan_drive_on_startup(self) -> None:
        with patch.object(google_drive, "_restore_cost_snapshot_cache", return_value=None), patch.object(
            google_drive, "get_drive_service"
        ) as service_factory:
            registry, snapshots = google_drive.load_drive_cost_snapshots(force=False)

        service_factory.assert_not_called()
        self.assertEqual([], registry.entries)
        self.assertEqual([], snapshots)

    def test_load_prompt_does_not_render_when_session_has_data(self) -> None:
        self.fake_st.session_state["clean_data"] = pd.DataFrame({"Sales Amount": [1.0]})

        rendered = google_drive.render_drive_data_load_prompt()

        self.assertFalse(rendered)
        self.assertEqual([], self.fake_st.button_calls)

    def test_load_prompt_renders_when_no_session_data(self) -> None:
        rendered = google_drive.render_drive_data_load_prompt()

        self.assertTrue(rendered)
        self.assertEqual("加载最新 Google Drive 数据", self.fake_st.button_calls[-1]["label"])
        self.assertFalse(self.fake_st.button_calls[-1]["disabled"])

    def test_load_prompt_disables_button_while_refresh_in_progress(self) -> None:
        self.fake_st.session_state["drive_refresh_in_progress"] = True
        self.fake_st.session_state["drive_refresh_started_at"] = google_drive.time.time()

        rendered = google_drive.render_drive_data_load_prompt()

        self.assertTrue(rendered)
        self.assertTrue(self.fake_st.button_calls[-1]["disabled"])

    def test_load_prompt_clears_stale_refresh_lock(self) -> None:
        self.fake_st.session_state["drive_refresh_in_progress"] = True
        self.fake_st.session_state["drive_refresh_started_at"] = google_drive.time.time() - (
            google_drive.REFRESH_STALE_LOCK_SECONDS + 5
        )

        rendered = google_drive.render_drive_data_load_prompt()

        self.assertTrue(rendered)
        self.assertFalse(self.fake_st.session_state["drive_refresh_in_progress"])
        self.assertFalse(self.fake_st.button_calls[-1]["disabled"])

    def test_repeated_click_does_not_start_second_refresh_when_locked(self) -> None:
        self.fake_st.session_state["drive_refresh_in_progress"] = True
        self.fake_st.session_state["drive_refresh_started_at"] = google_drive.time.time()
        self.fake_st.button_clicks["drive_main_load_button"] = True
        with patch.object(google_drive, "refresh_drive_data_transaction") as refresh:
            rendered = google_drive.render_drive_data_load_prompt()

        self.assertTrue(rendered)
        refresh.assert_not_called()

    def test_load_prompt_click_triggers_single_refresh_and_rerun(self) -> None:
        self.fake_st.button_clicks["drive_main_load_button"] = True

        def load():
            self.fake_st.session_state["clean_data"] = pd.DataFrame({"Sales Amount": [1.0]})
            return _status("loaded"), "加载完成"

        with patch.object(google_drive, "refresh_drive_data_transaction", side_effect=load) as refresh:
            rendered = google_drive.render_drive_data_load_prompt()

        self.assertTrue(rendered)
        refresh.assert_called_once_with()
        self.assertTrue(self.fake_st.rerun_called)
        self.assertFalse(self.fake_st.session_state["drive_refresh_in_progress"])
        self.assertEqual("加载完成", self.fake_st.session_state["drive_refresh_message"])

    def test_load_prompt_failure_releases_refresh_lock(self) -> None:
        self.fake_st.button_clicks["drive_main_load_button"] = True
        with patch.object(google_drive, "refresh_drive_data_transaction", side_effect=DriveUserError("network")):
            rendered = google_drive.render_drive_data_load_prompt()

        self.assertTrue(rendered)
        self.assertFalse(self.fake_st.session_state["drive_refresh_in_progress"])
        self.assertIn("Google Drive 数据加载失败", self.fake_st.session_state["drive_refresh_message"])

    def test_failed_load_keeps_retry_button_and_reason(self) -> None:
        key = "drive_main_load_button"
        self.fake_st.button_clicks[key] = True
        with patch.object(google_drive, "refresh_drive_data_transaction", return_value=(None, "销售文件解析超时")):
            google_drive.render_drive_data_load_prompt()

        self.fake_st.button_clicks[key] = False
        google_drive.render_drive_data_load_prompt()
        self.assertFalse(self.fake_st.button_calls[-1]["disabled"])
        self.assertFalse(self.fake_st.rerun_called)
        self.assertEqual("销售文件解析超时", self.fake_st.session_state["drive_refresh_message"])

    def test_load_prompt_timeout_releases_refresh_lock(self) -> None:
        self.fake_st.button_clicks["drive_main_load_button"] = True
        with patch.object(google_drive, "refresh_drive_data_transaction", side_effect=DriveUserError("Google Drive 数据加载超时")):
            rendered = google_drive.render_drive_data_load_prompt()

        self.assertTrue(rendered)
        self.assertFalse(self.fake_st.session_state["drive_refresh_in_progress"])
        self.assertIn("Google Drive 数据加载失败", self.fake_st.session_state["drive_refresh_message"])


if __name__ == "__main__":
    unittest.main()

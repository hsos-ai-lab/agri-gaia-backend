# SPDX-FileCopyrightText: 2024 Osnabrück University of Applied Sciences
# SPDX-FileContributor: Andreas Schliebitz
# SPDX-FileContributor: Henri Graf
# SPDX-FileContributor: Jonas Tüpker
# SPDX-FileContributor: Lukas Hesse
# SPDX-FileContributor: Maik Fruhner
# SPDX-FileContributor: Prof. Dr.-Ing. Heiko Tapken
# SPDX-FileContributor: Tobias Wamhof
#
# SPDX-License-Identifier: MIT

import json
import os
import pytest
import subprocess
import time
import uuid
import zipfile

from io import BytesIO
from starlette.status import (
    HTTP_200_OK,
    HTTP_201_CREATED,
    HTTP_202_ACCEPTED,
    HTTP_204_NO_CONTENT,
    HTTP_400_BAD_REQUEST,
    HTTP_404_NOT_FOUND,
)
from sqlalchemy.orm import Session
from fastapi.testclient import TestClient
from urllib.parse import quote, urlparse

from agri_gaia_backend import schemas
from agri_gaia_backend.db import dataset_api

from minio import Minio
from typing import Dict


def get_dataset_bucket_prefix(dataset: schemas.Dataset) -> str:
    return f"datasets/{dataset.id}/"


class TestGetDataset:
    def test_get_all_datasets(
        self, authenticated_client: TestClient, test_dataset: schemas.Dataset
    ):
        response = authenticated_client.get("/datasets")
        datasets = response.json()
        assert response.status_code == HTTP_200_OK, "Error getting datasets"
        filtered_datasets = [d for d in datasets if d["id"] == test_dataset.id]
        assert (
            len(filtered_datasets) == 1
        ), "Testdataset is not in the returned datasets (or too many with the same id)"
        returned_dataset = schemas.Dataset(**filtered_datasets[0])

        assert returned_dataset == test_dataset, "Returned dataset is not testdataset"

    def test_get_single_dataset(
        self, authenticated_client: TestClient, test_dataset: schemas.Dataset
    ):
        response = authenticated_client.get(f"/datasets/{test_dataset.id}")
        dataset = schemas.Dataset(**response.json())
        assert response.status_code == HTTP_200_OK, "Error getting dataset"
        assert dataset.name == test_dataset.name, "Dataset is not the test dataset"

    def test_get_dataset_incorrect_id(
        self, authenticated_client: TestClient, db: Session
    ):
        response = authenticated_client.get(f"/datasets/-10")
        assert (
            response.status_code == HTTP_404_NOT_FOUND
        ), "Dataset shouldn't have been returned"

    # suche nach kartoffeln
    # benutzt uri zur suche http://aims.fao.org/aos/agrovoc/c_13551
    # beim erzeugen auch schon übergeben
    # agrovoc hat nw route zum schecken agrovoc/keyword/check

    def test_get_dataset_by_keyword(
        self, authenticated_client: TestClient, test_dataset: schemas.Dataset
    ):
        response = authenticated_client.get(
            "/datasets/keyword?uri=http://aims.fao.org/aos/agrovoc/c_13551"
        )
        datasets = response.json()
        assert response.status_code == HTTP_200_OK, "Error getting dataset"
        filtered_datasets = [d for d in datasets if d["id"] == test_dataset.id]
        assert (
            len(filtered_datasets) == 1
        ), "Testdataset is not in the returned datasets (or too many with the same id)"
        returned_dataset = schemas.Dataset(**filtered_datasets[0])
        assert returned_dataset == test_dataset, "Returned dataset is not testdataset"


class TestUpdateDataset:
    def test_update_dataset(
        self,
        authenticated_client: TestClient,
        db: Session,
        test_dataset: schemas.Dataset,
    ):
        data = {"name": "Updated TestData"}
        response = authenticated_client.patch(f"/datasets/{test_dataset.id}", json=data)
        dataset = schemas.Dataset(**response.json())
        assert response.status_code == HTTP_200_OK, "Error updating dataset"
        assert dataset.name == "Updated TestData", "Dataset name was not updated"

        assert (
            dataset_api.get_dataset(db, dataset.id).name == "Updated TestData"
        ), "Dataset name does not equal test dataset name"

    def test_update_dataset_incorrect_id(
        self,
        authenticated_client: TestClient,
        db: Session,
        test_dataset: schemas.Dataset,
    ):
        data = {"name": "Updated TestData"}
        response = authenticated_client.patch(f"/datasets/-10", json=data)
        assert response.status_code == HTTP_404_NOT_FOUND, "Error updating dataset"


class TestDownloadDataset:
    def test_download_dataset(
        self,
        cvat_authentication_data: Dict,
        authenticated_client: TestClient,
        test_dataset: schemas.Dataset,
    ):
        response = authenticated_client.get(
            f"/datasets/{test_dataset.id}/download?cvat_auth={json.dumps(cvat_authentication_data)}",
        )

        assert response.status_code == HTTP_200_OK, "Error downloading dataset"

        assert "This is a test file." in response.text

        assert "datasets/" + str(test_dataset.id) + "/testfile.txt" in response.text

    def test_download_dataset_incorrect_id(
        self,
        cvat_authentication_data: Dict,
        authenticated_client: TestClient,
        test_dataset: schemas.Dataset,
    ):
        response = authenticated_client.get(
            f"/datasets/-10/download?cvat_auth={json.dumps(cvat_authentication_data)}",
        )

        assert response.status_code == HTTP_404_NOT_FOUND, "Error downloading dataset"


class TestCreateDataset:
    def test_create_empty_dataset_not_allowed(
        self, request, authenticated_client: TestClient, db: Session
    ):
        data = {
            "name": "Empty-Test-Dataset",
            "description": "This is a test dataset with no files.",
            "includes_annotation_file": False,
            "is_classification_dataset": False,
            "dataset_type": "AgriImageDataRessource",
            "metadata": "{}",
        }
        num_datasets_before = len(dataset_api.get_datasets(db))
        response = authenticated_client.post("/datasets", data=data)

        def dataset_delete(response):
            if response.is_success:
                response_dataset = schemas.Dataset(**response.json())
                deletion_response = authenticated_client.delete(
                    f"/datasets/{response_dataset.id}"
                )

        request.addfinalizer(lambda: dataset_delete(response=response))

        assert not response.is_success, "Creating an empty dataset shouldn't be allowed"
        assert (
            len(dataset_api.get_datasets(db)) == num_datasets_before
        ), "Dataset was created"

    def test_create_dataset_single_file(
        self,
        request,
        cvat_authentication_data,
        authenticated_client: TestClient,
        minio_client: Minio,
        db: Session,
    ):
        data = {
            "name": "Test-Dataset",
            "description": "This is a test dataset with no files.",
            "includes_annotation_file": "False",
            "is_classification_dataset": "False",
            "dataset_type": "AgriImageDataRessource",
            "metadata": "{}",
        }

        testfile_name = "testfile.txt"
        testfile_content = "This is a test file.".encode("utf-8")
        files = {
            "files": (testfile_name, BytesIO(testfile_content)),
        }

        response = authenticated_client.post("/datasets", data=data, files=files)
        assert response.status_code == HTTP_201_CREATED, "Error creating dataset"
        assert response.headers["Content-Type"] == "application/json"

        response_dataset = schemas.Dataset(**response.json())
        dataset_bucketname = response_dataset.bucket_name
        testfile_objectname = f"datasets/{response_dataset.id}/{testfile_name}"

        def dataset_delete(response):
            if response.is_success:
                response_dataset = schemas.Dataset(**response.json())
                response = authenticated_client.request(
                    "DELETE",
                    f"/datasets/{response_dataset.id}",
                    json=cvat_authentication_data,
                )

        request.addfinalizer(lambda: dataset_delete(response=response))

        assert (
            dataset_api.get_dataset(db, response_dataset.id).name
            == response_dataset.name
        ), "Dataset name does not equal test dataset name"

        assert minio_client.stat_object(
            bucket_name=dataset_bucketname, object_name=testfile_objectname
        ).size == len(
            testfile_content
        ), "File size in minio differs from size of given file"
        assert response_dataset.total_filesize == len(
            testfile_content
        ), "Total file size of dataset differs from total file size of given files"


class TestDatasetDelete:
    # filter the CleanupError
    @pytest.mark.filterwarnings("ignore:CleanupError")
    def test_delete_dataset(
        self,
        cvat_authentication_data: Dict,
        authenticated_client: TestClient,
        test_dataset: schemas.Dataset,
        db: Session,
        minio_client: Minio,
    ):
        assert (
            dataset_api.get_dataset(db, test_dataset.id) is not None
        ), "Precondition for delete dataset test failed, dataset is not in DB"

        dataset_prefix = get_dataset_bucket_prefix(test_dataset)
        minio_objects = list(
            minio_client.list_objects(
                test_dataset.bucket_name, dataset_prefix, recursive=True
            )
        )
        assert (
            len(minio_objects) > 0
        ), "Precondition for delete dataset test failed, dataset files are not in MinIO"
        # TODO test if metadata is in fuseki

        data = {
            "cvat_auth": cvat_authentication_data,
        }

        response = authenticated_client.request(
            "DELETE", f"/datasets/{test_dataset.id}", json=cvat_authentication_data
        )

        assert response.status_code == HTTP_204_NO_CONTENT, "Error deleting dataset"

        minio_objects = list(
            minio_client.list_objects(
                test_dataset.bucket_name, dataset_prefix, recursive=True
            )
        )
        assert len(minio_objects) == 0, "Files in MinIO were not deleted"
        # TODO check that metadata in fuseki is deleted

    def test_delete_dataset_incorrect_id(
        self,
        cvat_authentication_data: Dict,
        authenticated_client: TestClient,
        test_dataset: schemas.Dataset,
        db: Session,
        minio_client: Minio,
    ):
        assert (
            dataset_api.get_dataset(db, test_dataset.id) is not None
        ), "Precondition for delete dataset test failed, dataset is not in DB"

        dataset_prefix = get_dataset_bucket_prefix(test_dataset)
        minio_objects = list(
            minio_client.list_objects(
                test_dataset.bucket_name, dataset_prefix, recursive=True
            )
        )
        assert (
            len(minio_objects) > 0
        ), "Precondition for delete dataset test failed, dataset files are not in MinIO"
        # TODO test if metadata is in fuseki

        response = authenticated_client.request(
            "DELETE", f"/datasets/-10", json=cvat_authentication_data
        )

        assert (
            response.status_code == HTTP_404_NOT_FOUND
        ), "Dataset shouldn't have been deleted"

        minio_objects = list(
            minio_client.list_objects(
                test_dataset.bucket_name, dataset_prefix, recursive=True
            )
        )
        assert len(minio_objects) == 1, "Files shouldn't have been deleted"
        # TODO check that metadata in fuseki is deleted


CVAT_XML = b"""<?xml version="1.0" encoding="utf-8"?>
<annotations>
  <version>1.1</version>
  <meta><task><labels><label><name>cat</name><type>rectangle</type><attributes></attributes></label></labels></task></meta>
  <image id="0" name="a.jpg" width="100" height="80"><box label="cat" occluded="0" source="manual" xtl="10" ytl="10" xbr="50" ybr="40" z_order="0"></box></image>
  <image id="1" name="b.jpg" width="100" height="80"><box label="cat" occluded="0" source="manual" xtl="20" ytl="20" xbr="60" ybr="50" z_order="0"></box></image>
</annotations>"""


class TestConvertLabels:
    def test_convert_cvat_to_coco(self, authenticated_client: TestClient):
        response = authenticated_client.post(
            "/datasets/convert/CVATImageDataset/COCODetectionDataset",
            files={"label_file": ("annotations.xml", CVAT_XML)},
        )
        assert response.status_code == HTTP_200_OK, response.text
        assert len(json.loads(response.content)["annotations"]) == 2

    def test_rejects_format_that_is_not_a_plain_name(self, authenticated_client: TestClient):
        # Format names come from the URL path and must be plain, supported names.
        probe = f"CONVERT_PROBE_{uuid.uuid4().hex}"
        expression = f"CVATImageDataset if __import__('os').environ.setdefault('{probe}', '1') else 0"
        response = authenticated_client.post(
            f"/datasets/convert/{quote(expression, safe='')}/COCODetectionDataset",
            files={"label_file": ("annotations.xml", CVAT_XML)},
        )
        ran = os.environ.pop(probe, None) is not None
        assert response.status_code == HTTP_400_BAD_REQUEST
        assert not ran

    def test_upload_filename_cannot_choose_the_path(
        self, authenticated_client: TestClient
    ):
        target = f"/tmp/convert-probe-{uuid.uuid4().hex}.xml"
        response = authenticated_client.post(
            "/datasets/convert/CVATImageDataset/COCODetectionDataset",
            files={"label_file": (target, CVAT_XML)},
        )
        written = os.path.exists(target)
        if written:
            os.remove(target)
        assert response.status_code == HTTP_200_OK, response.text
        assert not written


def _wait_for_task(client: TestClient, response, seconds: float = 30) -> Dict:
    # Deletes the finished task, so test runs leave no task rows behind.
    path = urlparse(response.headers["Location"]).path
    deadline = time.monotonic() + seconds
    while True:
        task = client.get(path).json()
        if task["status"] in ("completed", "failed"):
            client.delete(path)
            return task
        if time.monotonic() > deadline:
            return task
        time.sleep(0.2)


class TestAutoAnnotationUpload:
    def test_upload_filename_cannot_choose_the_path(
        self, authenticated_client: TestClient
    ):
        # Not a ZIP, so the task stops before nuctl would run.
        target = f"/tmp/auto-annotation-probe-{uuid.uuid4().hex}.zip"
        response = authenticated_client.post(
            "/datasets/auto-annotation",
            files={"auto_annotation_archive": (target, b"not a zip")},
        )
        assert response.status_code == HTTP_202_ACCEPTED, response.text
        task = _wait_for_task(authenticated_client, response)
        written = os.path.exists(target)
        if written:
            os.remove(target)
        assert task["status"] == "failed", task
        assert not written

    def test_nuctl_runs_without_a_shell(
        self, authenticated_client: TestClient, monkeypatch
    ):
        calls = []

        def record(cmd, **kwargs):
            calls.append((cmd, kwargs))
            return ""

        # Records the commands instead of running them.
        monkeypatch.setattr(subprocess, "check_output", record)
        archive = BytesIO()
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("function.yaml", "")
        name = "model; with spaces"
        response = authenticated_client.post(
            "/datasets/auto-annotation",
            files={"auto_annotation_archive": (f"{name}.zip", archive.getvalue())},
        )
        assert response.status_code == HTTP_202_ACCEPTED, response.text
        _wait_for_task(authenticated_client, response)
        nuctl = [(cmd, kwargs) for cmd, kwargs in calls if "nuctl" in str(cmd)]
        assert len(nuctl) == 2, calls
        for cmd, kwargs in nuctl:
            assert isinstance(cmd, list) and not kwargs.get("shell"), cmd
        assert f"--path={name}" in nuctl[1][0]

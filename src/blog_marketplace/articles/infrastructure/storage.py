import boto3
from botocore.config import Config

from blog_marketplace.config import StorageSettings

storage_settings = StorageSettings()

public_s3 = boto3.client(
    "s3",
    endpoint_url=storage_settings.s3_public_endpoint,
    aws_access_key_id=storage_settings.minio_root_user,
    aws_secret_access_key=(storage_settings.minio_root_password.get_secret_value()),
    region_name="us-east-1",
    config=Config(
        signature_version="s3v4",
        s3={"addressing_style": "path"},
    ),
)


def get_image_url(image_key: str) -> str:
    return public_s3.generate_presigned_url(
        ClientMethod="get_object",
        Params={
            "Bucket": storage_settings.s3_bucket,
            "Key": image_key,
        },
        ExpiresIn=900,
    )

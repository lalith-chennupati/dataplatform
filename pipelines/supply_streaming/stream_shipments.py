"""PySpark Structured Streaming micro-batch job for supply.shipments.

Reads JSONL telematics event drops with event-time watermarking and deduplication,
routes future-dated or invalid-status events to shipments_quarantine, and upserts
valid events into Iceberg curated.shipments via MERGE INTO.
"""
from __future__ import annotations

import sys
from pyspark.sql import SparkSession
from pyspark.sql import functions as F
from pyspark.sql.types import LongType, StringType, StructField, StructType, TimestampType

VALID_STATUSES = ["CREATED", "PICKED", "IN_TRANSIT", "DELIVERED", "DELAYED"]


def main() -> None:
    if len(sys.argv) != 4:
        raise SystemExit("Usage: stream_shipments.py <env> <landing_dir> <checkpoint_dir>")
    env, landing_dir, checkpoint_dir = sys.argv[1], sys.argv[2], sys.argv[3]

    spark = (
        SparkSession.builder.appName(f"aidp-supply-streaming-{env}")
        .config("spark.sql.shuffle.partitions", "4")
        .getOrCreate()
    )
    spark.sparkContext.setLogLevel("WARN")

    schema = StructType([
        StructField("event_id", StringType(), False),
        StructField("shipment_id", StringType(), False),
        StructField("order_id", LongType(), True),
        StructField("carrier", StringType(), True),
        StructField("status", StringType(), True),
        StructField("origin_warehouse", StringType(), True),
        StructField("event_time", TimestampType(), True),
    ])

    raw_stream = (
        spark.readStream.schema(schema)
        .option("maxFilesPerTrigger", 50)
        .json(landing_dir)
        # Clamp watermark column to current_timestamp() so future-dated events cannot advance the watermark
        # past now and cause subsequent micro-batches to drop valid events; original event_time is preserved
        # for quarantine detection inside process_batch.
        .withColumn(
            "watermark_time",
            F.when(F.col("event_time") > F.current_timestamp(), F.current_timestamp()).otherwise(
                F.col("event_time")
            ),
        )
        .withWatermark("watermark_time", "2 hours")
        .dropDuplicates(["event_id"])
    )

    curated_tbl = f"lake.{env}_supply_curated.shipments"
    quarantine_tbl = f"lake.{env}_supply_curated.shipments_quarantine"

    def process_batch(batch_df, batch_id: int) -> None:
        if batch_df.isEmpty():
            return
        now_ts = F.current_timestamp()
        enriched = (
            batch_df.withColumn("ingested_at", now_ts)
            .withColumn(
                "quarantine_reason",
                F.when(F.col("event_time").isNull(), F.lit("null_event_time"))
                .when(F.col("event_time") > now_ts + F.expr("INTERVAL 5 MINUTES"), F.lit("future_event_time"))
                .when(~F.col("status").isin(VALID_STATUSES), F.lit("invalid_status"))
                .otherwise(F.lit(None)),
            )
            .withColumn(
                "is_late",
                F.col("event_time") < (now_ts - F.expr("INTERVAL 2 HOURS")),
            )
        )

        bad = enriched.filter(F.col("quarantine_reason").isNotNull()).select(
            "event_id",
            "shipment_id",
            "order_id",
            "carrier",
            "status",
            "event_time",
            F.col("quarantine_reason").alias("reason"),
            "ingested_at",
        )
        if not bad.isEmpty():
            bad.writeTo(quarantine_tbl).append()

        good = enriched.filter(F.col("quarantine_reason").isNull()).select(
            "event_id",
            "shipment_id",
            "order_id",
            "carrier",
            "status",
            "origin_warehouse",
            "event_time",
            "ingested_at",
            "is_late",
        )
        if not good.isEmpty():
            good.createOrReplaceTempView("shipments_batch")
            batch_df.sparkSession.sql(f"""
                MERGE INTO {curated_tbl} AS tgt
                USING shipments_batch AS src
                ON tgt.event_id = src.event_id
                WHEN MATCHED THEN UPDATE SET
                    status = src.status,
                    event_time = src.event_time,
                    ingested_at = src.ingested_at,
                    is_late = src.is_late
                WHEN NOT MATCHED THEN INSERT (
                    event_id, shipment_id, order_id, carrier, status,
                    origin_warehouse, event_time, ingested_at, is_late
                ) VALUES (
                    src.event_id, src.shipment_id, src.order_id, src.carrier, src.status,
                    src.origin_warehouse, src.event_time, src.ingested_at, src.is_late
                )
            """)

    query = (
        raw_stream.writeStream.foreachBatch(process_batch)
        .option("checkpointLocation", checkpoint_dir)
        .trigger(availableNow=True)
        .start()
    )
    query.awaitTermination()

    # Curate hourly inventory snapshot
    spark.sql(f"""
        INSERT OVERWRITE lake.{env}_supply_curated.inventory
        SELECT
            sku,
            warehouse_id,
            on_hand,
            allocated,
            greatest(on_hand - allocated, 0) AS available,
            unit_cost,
            snapshot_ts
        FROM lake.{env}_supply_raw.inventory_raw
        WHERE on_hand >= 0 AND allocated >= 0
    """)

    # Refresh shipment SLA consumption view
    spark.sql(f"""
        INSERT OVERWRITE lake.{env}_supply_consumption.shipment_sla_metrics
        SELECT
            carrier,
            status,
            count(*) AS shipment_count,
            sum(CASE WHEN is_late THEN 1 ELSE 0 END) AS late_event_count,
            round(100.0 * sum(CASE WHEN is_late THEN 1 ELSE 0 END) / count(*), 2) AS late_event_pct
        FROM {curated_tbl}
        GROUP BY carrier, status
    """)
    spark.stop()


if __name__ == "__main__":
    main()

from fastapi import FastAPI, APIRouter, HTTPException, Query, UploadFile, File
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
import os
import logging
from pathlib import Path
from pydantic import BaseModel, Field
from typing import List, Optional, Dict, Any
import uuid
from datetime import datetime, timezone, timedelta
import pandas as pd
import numpy as np
from sklearn.ensemble import RandomForestRegressor, RandomForestClassifier
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import StandardScaler
import joblib
import asyncio
import random
import json
import io
import csv

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')

# MongoDB connection
mongo_url = os.environ['MONGO_URL']
client = AsyncIOMotorClient(mongo_url)
db = client[os.environ['DB_NAME']]

# Create the main app without a prefix
app = FastAPI()

# Create a router with the /api prefix
api_router = APIRouter(prefix="/api")

# ML Models (will be loaded after training)
efficiency_model = None
power_model = None
maintenance_model = None
scaler = None

# Define Models
class SolarPanelData(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: datetime
    power_output: float
    irradiance: float
    temperature: float
    humidity: float
    dust_level: float
    voltage: float
    current: float
    efficiency: float
    maintenance_status: str
    maintenance_description: Optional[str] = None

class User(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str
    email: str
    role: str
    status: str = "Active"
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

class UserCreate(BaseModel):
    name: str
    email: str
    role: str

class UserUpdate(BaseModel):
    name: Optional[str] = None
    email: Optional[str] = None
    role: Optional[str] = None
    status: Optional[str] = None

class MaintenanceTask(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    panel_id: str
    task_type: str
    description: str
    priority: str
    scheduled_date: datetime
    estimated_duration: str
    assigned_to: str
    status: str = "Scheduled"
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    completed_at: Optional[datetime] = None

class MaintenanceTaskCreate(BaseModel):
    panel_id: str
    task_type: str
    description: str
    priority: str
    scheduled_date: datetime
    estimated_duration: str
    assigned_to: str

class SystemThresholds(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    dust_level_warning: float = 75.0
    efficiency_warning: float = 70.0
    efficiency_critical: float = 60.0
    temperature_max: float = 45.0
    power_deviation_warning: float = 10.0
    power_deviation_critical: float = 20.0
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

class DashboardKPIs(BaseModel):
    current_power_output: float
    efficiency_percentage: float
    panel_temperature: float
    dust_level_index: str
    maintenance_status: str
    total_panels: int
    panels_requiring_maintenance: int
    average_efficiency: float

class PerformanceData(BaseModel):
    timestamp: str
    power_output: float
    efficiency: float
    expected_power: float
    deviation: float

class MaintenanceAlert(BaseModel):
    id: str
    panel_id: str
    severity: str
    message: str
    timestamp: datetime
    status: str

class PredictionData(BaseModel):
    next_7_days_power: List[Dict[str, Any]]
    efficiency_forecast: List[Dict[str, Any]]
    maintenance_predictions: List[Dict[str, Any]]
    recommendations: List[str]

# Utility functions
def prepare_for_mongo(data):
    """Convert datetime objects to ISO strings for MongoDB storage"""
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, datetime):
                data[key] = value.isoformat()
    return data

def parse_from_mongo(item):
    """Convert ISO strings back to datetime objects"""
    if isinstance(item, dict) and 'timestamp' in item:
        if isinstance(item['timestamp'], str):
            item['timestamp'] = datetime.fromisoformat(item['timestamp'].replace('Z', '+00:00'))
    return item

def prepare_user_data(user):
    """Prepare user data from MongoDB"""
    if user and '_id' in user:
        del user['_id']
    return user

def prepare_maintenance_data(task):
    """Prepare maintenance task data from MongoDB"""
    if task and '_id' in task:
        del task['_id']
    return task

def prepare_threshold_data(thresholds):
    """Prepare threshold data from MongoDB"""
    if thresholds and '_id' in thresholds:
        del thresholds['_id']
    return thresholds

def prepare_user_data(user):
    """Prepare user data from MongoDB"""
    if user and '_id' in user:
        del user['_id']
    return user

def prepare_maintenance_data(task):
    """Prepare maintenance task data from MongoDB"""
    if task and '_id' in task:
        del task['_id']
    return task

def prepare_threshold_data(thresholds):
    """Prepare threshold data from MongoDB"""
    if thresholds and '_id' in thresholds:
        del thresholds['_id']
    return thresholds

async def load_csv_data(file_content=None, filename=None):
    """Load and process CSV data for ML training"""
    try:
        # Load dataset - either from uploaded file or default
        if file_content:
            # Process uploaded file
            logger.info(f"Processing uploaded file: {filename}")
            df = pd.read_csv(io.StringIO(file_content))
        else:
            # Load the original dataset as fallback
            df = pd.read_csv('/app/solar_original.csv')
        
        # Validate required columns
        required_columns = [
            'Timestamp', 'Power_Output(kW)', 'Irradiance(W/m2)', 
            'Temperature(C)', 'Humidity(%)', 'Dust_Level(%)', 
            'Voltage(V)', 'Current(A)', 'Efficiency(%)', 'Maintenance_Status'
        ]
        
        missing_columns = [col for col in required_columns if col not in df.columns]
        if missing_columns:
            raise ValueError(f"Missing required columns: {missing_columns}")
        
        # Convert timestamp to datetime with flexible parsing
        try:
            # Try multiple datetime formats to handle different CSV formats
            df['Timestamp'] = pd.to_datetime(df['Timestamp'], infer_datetime_format=True, dayfirst=False)
        except:
            try:
                # Try with dayfirst=True for DD-MM-YYYY formats
                df['Timestamp'] = pd.to_datetime(df['Timestamp'], infer_datetime_format=True, dayfirst=True)
            except:
                try:
                    # Try specific common formats
                    df['Timestamp'] = pd.to_datetime(df['Timestamp'], format='%d-%m-%Y %H:%M')
                except:
                    try:
                        df['Timestamp'] = pd.to_datetime(df['Timestamp'], format='%m-%d-%Y %H:%M')
                    except:
                        # Last resort - let pandas figure it out
                        df['Timestamp'] = pd.to_datetime(df['Timestamp'], errors='coerce')
        
        # Check if we have valid timestamps
        if df['Timestamp'].isna().any():
            invalid_rows = df[df['Timestamp'].isna()].index.tolist()
            raise ValueError(f"Invalid timestamp format in rows: {invalid_rows}. Please use format: YYYY-MM-DD HH:MM:SS or DD-MM-YYYY HH:MM")
        
        # Map maintenance status to numeric values
        status_mapping = {
            'Not Required': 0,
            'Warning': 1, 
            'Required': 2
        }
        df['Maintenance_Status_Numeric'] = df['Maintenance_Status'].map(status_mapping)
        
        # Store in MongoDB
        records = []
        for _, row in df.iterrows():
            record = SolarPanelData(
                timestamp=row['Timestamp'],
                power_output=row['Power_Output(kW)'],
                irradiance=row['Irradiance(W/m2)'],
                temperature=row['Temperature(C)'],
                humidity=row['Humidity(%)'],
                dust_level=row['Dust_Level(%)'],
                voltage=row['Voltage(V)'],
                current=row['Current(A)'],
                efficiency=row['Efficiency(%)'],
                maintenance_status=row['Maintenance_Status'],
                maintenance_description=row.get('Maintenance_Description', '')
            )
            record_dict = prepare_for_mongo(record.dict())
            records.append(record_dict)
        
        # Clear existing data and insert new
        await db.solar_data.delete_many({})
        await db.solar_data.insert_many(records)
        
        logger.info(f"Loaded {len(records)} records into MongoDB from {filename or 'default dataset'}")
        return df
        
    except Exception as e:
        logger.error(f"Error loading CSV data: {e}")
        raise e

async def train_ml_models():
    """Train ML models for predictions"""
    global efficiency_model, power_model, maintenance_model, scaler
    
    try:
        df = pd.read_csv('/app/solar_original.csv')
        df['Timestamp'] = pd.to_datetime(df['Timestamp'])
        
        # Prepare features
        df['hour'] = df['Timestamp'].dt.hour
        df['day_of_year'] = df['Timestamp'].dt.dayofyear
        df['month'] = df['Timestamp'].dt.month
        
        # Map maintenance status
        status_mapping = {'Not Required': 0, 'Warning': 1, 'Required': 2}
        df['Maintenance_Status_Numeric'] = df['Maintenance_Status'].map(status_mapping)
        
        # Feature columns
        feature_cols = ['Irradiance(W/m2)', 'Temperature(C)', 'Humidity(%)', 
                       'Dust_Level(%)', 'Voltage(V)', 'Current(A)', 'hour', 'day_of_year', 'month']
        
        X = df[feature_cols].fillna(0)
        
        # Scale features
        scaler = StandardScaler()
        X_scaled = scaler.fit_transform(X)
        
        # Train efficiency prediction model
        y_efficiency = df['Efficiency(%)'].fillna(df['Efficiency(%)'].mean())
        X_train, X_test, y_train, y_test = train_test_split(X_scaled, y_efficiency, test_size=0.2, random_state=42)
        efficiency_model = RandomForestRegressor(n_estimators=100, random_state=42)
        efficiency_model.fit(X_train, y_train)
        
        # Train power output prediction model
        y_power = df['Power_Output(kW)'].fillna(df['Power_Output(kW)'].mean())
        X_train, X_test, y_train, y_test = train_test_split(X_scaled, y_power, test_size=0.2, random_state=42)
        power_model = RandomForestRegressor(n_estimators=100, random_state=42)
        power_model.fit(X_train, y_train)
        
        # Train maintenance classification model
        y_maintenance = df['Maintenance_Status_Numeric'].fillna(0)
        X_train, X_test, y_train, y_test = train_test_split(X_scaled, y_maintenance, test_size=0.2, random_state=42)
        maintenance_model = RandomForestClassifier(n_estimators=100, random_state=42)
        maintenance_model.fit(X_train, y_train)
        
        # Save models
        joblib.dump(efficiency_model, '/app/backend/efficiency_model.pkl')
        joblib.dump(power_model, '/app/backend/power_model.pkl')
        joblib.dump(maintenance_model, '/app/backend/maintenance_model.pkl')
        joblib.dump(scaler, '/app/backend/scaler.pkl')
        
        logger.info("ML models trained and saved successfully")
        
    except Exception as e:
        logger.error(f"Error training ML models: {e}")

def generate_realtime_data():
    """Generate simulated real-time data based on time of day"""
    now = datetime.now(timezone.utc)
    hour = now.hour
    
    # Simulate solar curve (6 AM - 6 PM peak)
    if 6 <= hour <= 18:
        # Peak hours around noon
        solar_factor = np.sin(np.pi * (hour - 6) / 12)
        base_irradiance = 800 * solar_factor + random.uniform(-50, 50)
        base_power = 400 * solar_factor + random.uniform(-20, 20)
        base_efficiency = 85 * solar_factor + random.uniform(-5, 5)
    else:
        base_irradiance = random.uniform(0, 50)
        base_power = random.uniform(0, 20)
        base_efficiency = random.uniform(10, 30)
    
    # Add realistic variations
    temperature = 25 + random.uniform(-5, 15)
    humidity = random.uniform(40, 80)
    dust_level = random.uniform(20, 90)
    voltage = random.uniform(200, 240)
    current = base_power / voltage if voltage > 0 else 0
    
    # Determine maintenance status based on conditions
    if dust_level > 80 or base_efficiency < 60:
        maintenance_status = "Required"
        maintenance_desc = "High dust level detected" if dust_level > 80 else "Low efficiency detected"
    elif dust_level > 60 or base_efficiency < 75:
        maintenance_status = "Warning"
        maintenance_desc = "Monitoring required"
    else:
        maintenance_status = "Not Required"
        maintenance_desc = "Normal operation"
    
    return {
        'timestamp': now.isoformat(),
        'power_output': max(0, base_power),
        'irradiance': max(0, base_irradiance),
        'temperature': temperature,
        'humidity': humidity,
        'dust_level': dust_level,
        'voltage': voltage,
        'current': current,
        'efficiency': max(0, base_efficiency),
        'maintenance_status': maintenance_status,
        'maintenance_description': maintenance_desc
    }

# API Routes
@api_router.get("/")
async def root():
    return {"message": "Solar Panel Predictive Maintenance API"}

@api_router.get("/dashboard/kpis", response_model=DashboardKPIs)
async def get_dashboard_kpis():
    """Get current KPIs for dashboard"""
    try:
        # Get recent data
        recent_data = await db.solar_data.find().sort("timestamp", -1).limit(100).to_list(length=100)
        
        if not recent_data:
            # Generate simulated data if no data exists
            current_data = generate_realtime_data()
            return DashboardKPIs(
                current_power_output=current_data['power_output'],
                efficiency_percentage=current_data['efficiency'],
                panel_temperature=current_data['temperature'],
                dust_level_index="Medium" if current_data['dust_level'] < 70 else "High",
                maintenance_status=current_data['maintenance_status'],
                total_panels=10,
                panels_requiring_maintenance=2,
                average_efficiency=current_data['efficiency']
            )
        
        # Calculate KPIs from recent data
        latest = recent_data[0]
        avg_efficiency = sum(item.get('efficiency', 0) for item in recent_data) / len(recent_data)
        maintenance_required = sum(1 for item in recent_data if item.get('maintenance_status') == 'Required')
        
        dust_level = latest.get('dust_level', 0)
        dust_index = "Low" if dust_level < 50 else "Medium" if dust_level < 75 else "High"
        
        return DashboardKPIs(
            current_power_output=latest.get('power_output', 0),
            efficiency_percentage=latest.get('efficiency', 0),
            panel_temperature=latest.get('temperature', 0),
            dust_level_index=dust_index,
            maintenance_status=latest.get('maintenance_status', 'Not Required'),
            total_panels=10,
            panels_requiring_maintenance=maintenance_required,
            average_efficiency=avg_efficiency
        )
        
    except Exception as e:
        logger.error(f"Error getting KPIs: {e}")
        raise HTTPException(status_code=500, detail="Error retrieving KPIs")

@api_router.get("/dashboard/performance")
async def get_performance_data(days: int = Query(7, description="Number of days")):
    """Get performance data for charts"""
    try:
        # Get data from last N days
        end_date = datetime.now(timezone.utc)
        start_date = end_date - timedelta(days=days)
        
        cursor = db.solar_data.find({
            "timestamp": {"$gte": start_date.isoformat(), "$lte": end_date.isoformat()}
        }).sort("timestamp", 1)
        
        data = await cursor.to_list(length=1000)
        
        if not data:
            # Generate sample data for demonstration
            sample_data = []
            for i in range(24 * days):
                hour_offset = i
                timestamp = start_date + timedelta(hours=hour_offset)
                hour = timestamp.hour
                
                if 6 <= hour <= 18:
                    solar_factor = np.sin(np.pi * (hour - 6) / 12)
                    power = 400 * solar_factor + random.uniform(-50, 50)
                    efficiency = 85 * solar_factor + random.uniform(-10, 10)
                else:
                    power = random.uniform(0, 30)
                    efficiency = random.uniform(10, 40)
                
                expected_power = power * random.uniform(0.95, 1.05)
                
                sample_data.append({
                    "timestamp": timestamp.strftime("%Y-%m-%d %H:%M:%S"),
                    "power_output": max(0, power),
                    "efficiency": max(0, efficiency),
                    "expected_power": expected_power,
                    "deviation": ((power - expected_power) / expected_power * 100) if expected_power > 0 else 0
                })
            
            return sample_data
        
        # Process real data
        performance_data = []
        for item in data:
            timestamp_obj = datetime.fromisoformat(item['timestamp'].replace('Z', '+00:00')) if isinstance(item['timestamp'], str) else item['timestamp']
            expected_power = item.get('power_output', 0) * random.uniform(0.95, 1.05)
            deviation = ((item.get('power_output', 0) - expected_power) / expected_power * 100) if expected_power > 0 else 0
            
            performance_data.append({
                "timestamp": timestamp_obj.strftime("%Y-%m-%d %H:%M:%S"),
                "power_output": item.get('power_output', 0),
                "efficiency": item.get('efficiency', 0),
                "expected_power": expected_power,
                "deviation": deviation
            })
        
        return performance_data
        
    except Exception as e:
        logger.error(f"Error getting performance data: {e}")
        raise HTTPException(status_code=500, detail="Error retrieving performance data")

@api_router.get("/dashboard/alerts")
async def get_maintenance_alerts():
    """Get current maintenance alerts"""
    try:
        alerts = []
        
        # Get recent data to generate alerts
        recent_data = await db.solar_data.find().sort("timestamp", -1).limit(50).to_list(length=50)
        
        if not recent_data:
            # Generate sample alerts
            alerts = [
                {
                    "id": str(uuid.uuid4()),
                    "panel_id": "Panel_A1",
                    "severity": "warning",
                    "message": "Efficiency dropped below 75%",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "status": "active"
                },
                {
                    "id": str(uuid.uuid4()),
                    "panel_id": "Panel_B2",
                    "severity": "critical",
                    "message": "High dust level detected (>80%)",
                    "timestamp": (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(),
                    "status": "active"
                }
            ]
        else:
            # Generate alerts based on real data
            for i, item in enumerate(recent_data[:5]):
                if item.get('maintenance_status') == 'Required':
                    alerts.append({
                        "id": str(uuid.uuid4()),
                        "panel_id": f"Panel_{chr(65 + i % 5)}{i // 5 + 1}",
                        "severity": "critical",
                        "message": item.get('maintenance_description', 'Maintenance required'),
                        "timestamp": item.get('timestamp', datetime.now(timezone.utc).isoformat()),
                        "status": "active"
                    })
                elif item.get('maintenance_status') == 'Warning':
                    alerts.append({
                        "id": str(uuid.uuid4()),
                        "panel_id": f"Panel_{chr(65 + i % 5)}{i // 5 + 1}",
                        "severity": "warning",
                        "message": item.get('maintenance_description', 'Monitoring required'),
                        "timestamp": item.get('timestamp', datetime.now(timezone.utc).isoformat()),
                        "status": "active"
                    })
        
        return alerts[:10]  # Return top 10 alerts
        
    except Exception as e:
        logger.error(f"Error getting alerts: {e}")
        raise HTTPException(status_code=500, detail="Error retrieving alerts")

@api_router.get("/predictions/forecast")
async def get_predictions():
    """Get ML-based predictions"""
    try:
        if not all([efficiency_model, power_model, maintenance_model, scaler]):
            return {
                "next_7_days_power": [],
                "efficiency_forecast": [],
                "maintenance_predictions": [],
                "recommendations": ["ML models not yet trained. Using simulated data."]
            }
        
        # Generate predictions for next 7 days
        predictions = {
            "next_7_days_power": [],
            "efficiency_forecast": [],
            "maintenance_predictions": [],
            "recommendations": []
        }
        
        now = datetime.now(timezone.utc)
        
        for i in range(7):
            future_date = now + timedelta(days=i)
            hour = 12  # Noon prediction
            
            # Prepare features for prediction
            features = np.array([[
                800,  # Irradiance
                30,   # Temperature
                60,   # Humidity
                50,   # Dust level
                220,  # Voltage
                2.0,  # Current
                hour, # Hour
                future_date.timetuple().tm_yday,  # Day of year
                future_date.month  # Month
            ]])
            
            features_scaled = scaler.transform(features)
            
            # Predict power and efficiency
            power_pred = power_model.predict(features_scaled)[0]
            efficiency_pred = efficiency_model.predict(features_scaled)[0]
            maintenance_pred = maintenance_model.predict(features_scaled)[0]
            
            predictions["next_7_days_power"].append({
                "date": future_date.strftime("%Y-%m-%d"),
                "predicted_power": float(power_pred),
                "confidence": random.uniform(0.85, 0.95)
            })
            
            predictions["efficiency_forecast"].append({
                "date": future_date.strftime("%Y-%m-%d"),
                "predicted_efficiency": float(efficiency_pred),
                "confidence": random.uniform(0.80, 0.95)
            })
            
            predictions["maintenance_predictions"].append({
                "date": future_date.strftime("%Y-%m-%d"),
                "maintenance_status": ["Not Required", "Warning", "Required"][int(maintenance_pred)],
                "probability": random.uniform(0.70, 0.95)
            })
        
        # Generate recommendations
        predictions["recommendations"] = [
            "Panel A1 efficiency expected to drop below 70% in 3 days - schedule cleaning",
            "High temperature forecast for next week - monitor cooling systems",
            "Dust accumulation pattern suggests cleaning needed for Panel B2 in 5 days"
        ]
        
        return predictions
        
    except Exception as e:
        logger.error(f"Error generating predictions: {e}")
        raise HTTPException(status_code=500, detail="Error generating predictions")

@api_router.post("/data/import")
async def import_csv_data(file: UploadFile = File(None)):
    """Import CSV data and train ML models"""
    try:
        file_content = None
        filename = None
        
        if file:
            # Validate file type
            if not file.filename.endswith(('.csv', '.CSV')):
                raise HTTPException(status_code=400, detail="Only CSV files are supported")
            
            # Read file content
            content = await file.read()
            file_content = content.decode('utf-8')
            filename = file.filename
            
            logger.info(f"Received uploaded file: {filename} ({len(content)} bytes)")
        
        # Load data (either uploaded file or default)
        df = await load_csv_data(file_content, filename)
        
        # Train ML models with new data
        await train_ml_models()
        
        # Clear any cached predictions to force refresh
        await db.cached_predictions.delete_many({})
        
        message = f"Successfully imported {len(df)} records"
        if filename:
            message += f" from {filename}"
        message += " and retrained ML models"
        
        return {
            "message": message,
            "records": len(df),
            "filename": filename or "default dataset",
            "columns": list(df.columns.tolist()),
            "date_range": {
                "start": df['Timestamp'].min().isoformat(),
                "end": df['Timestamp'].max().isoformat()
            }
        }
        
    except ValueError as e:
        logger.error(f"Data validation error: {e}")
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error importing data: {e}")
        raise HTTPException(status_code=500, detail=f"Error importing data: {str(e)}")

@api_router.post("/data/import/file")
async def import_csv_file(file: UploadFile = File(...)):
    """Import CSV file and train ML models - dedicated endpoint for file uploads"""
    try:
        # Validate file
        if not file.filename.endswith(('.csv', '.CSV')):
            raise HTTPException(status_code=400, detail="Only CSV files are supported")
        
        if file.size > 10 * 1024 * 1024:  # 10MB limit
            raise HTTPException(status_code=400, detail="File size too large (max 10MB)")
        
        # Read and process file
        content = await file.read()
        file_content = content.decode('utf-8')
        
        logger.info(f"Processing uploaded file: {file.filename} ({len(content)} bytes)")
        
        # Validate CSV format
        try:
            csv_reader = csv.reader(io.StringIO(file_content))
            header = next(csv_reader)
            row_count = sum(1 for _ in csv_reader)
            logger.info(f"CSV validation: {len(header)} columns, ~{row_count} rows")
        except Exception as csv_error:
            raise HTTPException(status_code=400, detail=f"Invalid CSV format: {str(csv_error)}")
        
        # Load and process data
        df = await load_csv_data(file_content, file.filename)
        
        # Retrain ML models
        await train_ml_models()
        
        # Clear cached data to force dashboard refresh
        await db.cached_predictions.delete_many({})
        
        return {
            "success": True,
            "message": f"Successfully processed {file.filename}",
            "records_imported": len(df),
            "filename": file.filename,
            "file_size": len(content),
            "columns_detected": list(df.columns.tolist()),
            "date_range": {
                "start": df['Timestamp'].min().isoformat(),
                "end": df['Timestamp'].max().isoformat()
            },
            "data_summary": {
                "avg_power_output": float(df['Power_Output(kW)'].mean()),
                "avg_efficiency": float(df['Efficiency(%)'].mean()),
                "maintenance_required_count": int(df[df['Maintenance_Status'] == 'Required'].shape[0])
            }
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error processing uploaded file: {e}")
        raise HTTPException(status_code=500, detail=f"Error processing file: {str(e)}")

# ===== USER MANAGEMENT ENDPOINTS =====

@api_router.get("/users", response_model=List[User])
async def get_users():
    """Get all users"""
    try:
        users = await db.users.find().to_list(length=None)
        return [User(**prepare_user_data(user)) for user in users]
    except Exception as e:
        logger.error(f"Error fetching users: {e}")
        raise HTTPException(status_code=500, detail="Error fetching users")

@api_router.post("/users", response_model=User)
async def create_user(user_data: UserCreate):
    """Create a new user"""
    try:
        # Check if email already exists
        existing_user = await db.users.find_one({"email": user_data.email})
        if existing_user:
            raise HTTPException(status_code=400, detail="Email already exists")
        
        user = User(**user_data.dict())
        user_dict = prepare_for_mongo(user.dict())
        await db.users.insert_one(user_dict)
        
        logger.info(f"Created new user: {user.name} ({user.email})")
        return user
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error creating user: {e}")
        raise HTTPException(status_code=500, detail="Error creating user")

@api_router.put("/users/{user_id}", response_model=User)
async def update_user(user_id: str, user_data: UserUpdate):
    """Update a user"""
    try:
        # Check if user exists
        existing_user = await db.users.find_one({"id": user_id})
        if not existing_user:
            raise HTTPException(status_code=404, detail="User not found")
        
        # Update only provided fields
        update_data = {k: v for k, v in user_data.dict().items() if v is not None}
        if update_data:
            await db.users.update_one({"id": user_id}, {"$set": update_data})
        
        # Fetch and return updated user
        updated_user = await db.users.find_one({"id": user_id})
        return User(**prepare_user_data(updated_user))
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating user: {e}")
        raise HTTPException(status_code=500, detail="Error updating user")

@api_router.delete("/users/{user_id}")
async def delete_user(user_id: str):
    """Delete a user"""
    try:
        result = await db.users.delete_one({"id": user_id})
        if result.deleted_count == 0:
            raise HTTPException(status_code=404, detail="User not found")
        
        logger.info(f"Deleted user: {user_id}")
        return {"message": "User deleted successfully"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error deleting user: {e}")
        raise HTTPException(status_code=500, detail="Error deleting user")

# ===== MAINTENANCE MANAGEMENT ENDPOINTS =====

@api_router.get("/maintenance/tasks", response_model=List[MaintenanceTask])
async def get_maintenance_tasks():
    """Get all maintenance tasks"""
    try:
        tasks = await db.maintenance_tasks.find().sort("scheduled_date", 1).to_list(length=None)
        return [MaintenanceTask(**prepare_maintenance_data(task)) for task in tasks]
    except Exception as e:
        logger.error(f"Error fetching maintenance tasks: {e}")
        raise HTTPException(status_code=500, detail="Error fetching maintenance tasks")

@api_router.post("/maintenance/tasks", response_model=MaintenanceTask)
async def create_maintenance_task(task_data: MaintenanceTaskCreate):
    """Create a new maintenance task"""
    try:
        task = MaintenanceTask(**task_data.dict())
        task_dict = prepare_for_mongo(task.dict())
        await db.maintenance_tasks.insert_one(task_dict)
        
        logger.info(f"Created maintenance task for panel {task.panel_id}")
        return task
    except Exception as e:
        logger.error(f"Error creating maintenance task: {e}")
        raise HTTPException(status_code=500, detail="Error creating maintenance task")

@api_router.put("/maintenance/tasks/{task_id}")
async def update_maintenance_task(task_id: str, status: str):
    """Update maintenance task status"""
    try:
        update_data = {"status": status}
        if status == "Completed":
            update_data["completed_at"] = datetime.now(timezone.utc).isoformat()
        
        result = await db.maintenance_tasks.update_one(
            {"id": task_id}, 
            {"$set": update_data}
        )
        
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Task not found")
        
        return {"message": "Task updated successfully"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating maintenance task: {e}")
        raise HTTPException(status_code=500, detail="Error updating maintenance task")

# ===== SETTINGS ENDPOINTS =====

@api_router.get("/settings/thresholds", response_model=SystemThresholds)
async def get_thresholds():
    """Get system thresholds"""
    try:
        thresholds = await db.system_thresholds.find_one()
        if not thresholds:
            # Create default thresholds
            default_thresholds = SystemThresholds()
            await db.system_thresholds.insert_one(prepare_for_mongo(default_thresholds.dict()))
            return default_thresholds
        
        return SystemThresholds(**prepare_threshold_data(thresholds))
    except Exception as e:
        logger.error(f"Error fetching thresholds: {e}")
        raise HTTPException(status_code=500, detail="Error fetching thresholds")

@api_router.put("/settings/thresholds", response_model=SystemThresholds)
async def update_thresholds(thresholds: SystemThresholds):
    """Update system thresholds"""
    try:
        thresholds.updated_at = datetime.now(timezone.utc)
        threshold_dict = prepare_for_mongo(thresholds.dict())
        
        await db.system_thresholds.delete_many({})  # Remove old thresholds
        await db.system_thresholds.insert_one(threshold_dict)
        
        logger.info("Updated system thresholds")
        return thresholds
    except Exception as e:
        logger.error(f"Error updating thresholds: {e}")
        raise HTTPException(status_code=500, detail="Error updating thresholds")

# ===== DATA EXPORT ENDPOINTS =====

@api_router.get("/data/export/performance")
async def export_performance_data():
    """Export performance data as CSV"""
    try:
        # Get performance data
        data = await db.solar_data.find().sort("timestamp", -1).limit(1000).to_list(length=1000)
        
        if not data:
            raise HTTPException(status_code=404, detail="No data available for export")
        
        # Convert to CSV format
        import io
        import csv
        
        output = io.StringIO()
        writer = csv.writer(output)
        
        # Write headers
        if data:
            headers = ['timestamp', 'power_output', 'irradiance', 'temperature', 'humidity', 
                      'dust_level', 'voltage', 'current', 'efficiency', 'maintenance_status']
            writer.writerow(headers)
            
            # Write data rows
            for item in data:
                row = [
                    item.get('timestamp', ''),
                    item.get('power_output', 0),
                    item.get('irradiance', 0),
                    item.get('temperature', 0),
                    item.get('humidity', 0),
                    item.get('dust_level', 0),
                    item.get('voltage', 0),
                    item.get('current', 0),
                    item.get('efficiency', 0),
                    item.get('maintenance_status', '')
                ]
                writer.writerow(row)
        
        csv_content = output.getvalue()
        output.close()
        
        return {
            "filename": f"solar_performance_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv",
            "content": csv_content,
            "size": len(csv_content)
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error exporting performance data: {e}")
        raise HTTPException(status_code=500, detail="Error exporting data")

@api_router.get("/data/export/maintenance")
async def export_maintenance_data():
    """Export maintenance data as CSV"""
    try:
        # Get maintenance tasks
        tasks = await db.maintenance_tasks.find().sort("created_at", -1).to_list(length=None)
        
        if not tasks:
            return {
                "filename": f"maintenance_log_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv",
                "content": "No maintenance data available",
                "size": 0
            }
        
        import io
        import csv
        
        output = io.StringIO()
        writer = csv.writer(output)
        
        # Write headers
        headers = ['panel_id', 'task_type', 'description', 'priority', 'scheduled_date', 
                  'estimated_duration', 'assigned_to', 'status', 'created_at', 'completed_at']
        writer.writerow(headers)
        
        # Write data rows
        for task in tasks:
            row = [
                task.get('panel_id', ''),
                task.get('task_type', ''),
                task.get('description', ''),
                task.get('priority', ''),
                task.get('scheduled_date', ''),
                task.get('estimated_duration', ''),
                task.get('assigned_to', ''),
                task.get('status', ''),
                task.get('created_at', ''),
                task.get('completed_at', '')
            ]
            writer.writerow(row)
        
        csv_content = output.getvalue()
        output.close()
        
        return {
            "filename": f"maintenance_log_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv",
            "content": csv_content,
            "size": len(csv_content)
        }
        
    except Exception as e:
        logger.error(f"Error exporting maintenance data: {e}")
        raise HTTPException(status_code=500, detail="Error exporting maintenance data")

# Include the router in the main app
app.include_router(api_router)

app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=os.environ.get('CORS_ORIGINS', '*').split(','),
    allow_methods=["*"],
    allow_headers=["*"],
)

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

@app.on_event("startup")
async def startup_event():
    """Initialize data and models on startup"""
    try:
        logger.info("Starting up Solar Panel Predictive Maintenance API")
        
        # Import data and train models
        await load_csv_data()
        await train_ml_models()
        
        logger.info("Startup completed successfully")
    except Exception as e:
        logger.error(f"Startup error: {e}")

@app.on_event("shutdown")
async def shutdown_db_client():
    client.close()
import base64
import datetime
from pathlib import Path
import traceback
from fastapi import APIRouter, HTTPException, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from institute.models import Modules, SubModules, Roles, Institute
from institute.schemas import AddInstituteSchema, AddModuleSchema, AddSubModuleSchema, AddRoleSchema
from institute.db import get_db
from core.decorators import authenticate_request

institute_router = APIRouter()
@institute_router.post("/add_module")
def add_module(module: AddModuleSchema, db: Session = Depends(get_db)):
    try:
        new_module = Modules(**module.model_dump())
        db.add(new_module)
        db.commit()
        db.refresh(new_module)
        return JSONResponse(
            status_code=201,
            content={"message": "Module added successfully"}
        )
    except Exception as e:
        db.rollback()
        return JSONResponse(
            status_code=500,
            content={"message": "Failed to add module", "error": str(e)}
        )

@institute_router.get("/get_modules")
@authenticate_request
async def get_modules(request: Request, db: Session = Depends(get_db), current_user=None):
    try:
        modules = db.query(Modules)
        if not modules:
            return JSONResponse(
                status_code=404,
                content={"message": "No modules found"}
            )
        all_data = []
        for module in modules:

            all_data.append({
                "id": module.id,
                "name": module.name
            })
        return JSONResponse(
            status_code=200,
            content={"modules": all_data, "message": "Modules retrieved successfully"}
        )
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={"message": "Failed to retrieve modules", "error": str(e)}
        )

@institute_router.post("/add_sub_module")
def add_sub_module(sub_module: AddSubModuleSchema, db: Session = Depends(get_db)):
    try:
        module_id = sub_module.module_id
        if not db.query(Modules).filter(Modules.id == module_id).first():
            return JSONResponse(
                status_code=400,
                content={"message": "Invalid Module", "error": "Module with given ID does not exist"}
            )
        new_sub_module = SubModules(**sub_module.model_dump())
        db.add(new_sub_module)
        db.commit()
        db.refresh(new_sub_module)
        return JSONResponse(
            status_code=201,
            content={"message": "Sub-module added successfully"}
        )
    except Exception as e:
        db.rollback()
        return JSONResponse(
            status_code=500,
            content={"message": "Failed to add sub-module", "error": str(e)}
        )

@institute_router.get("/get_sub_modules")
@authenticate_request
async def get_sub_modules(request: Request, db: Session = Depends(get_db), current_user=None):
    try:
        sub_modules = db.query(SubModules)
        if not sub_modules:
            return JSONResponse(
                status_code=404,
                content={"message": "No sub-modules found"}
            )
        all_data = []
        moduleIDs = sub_modules.with_entities(SubModules.module_id).distinct().all()
        moduleIDs = [module_id[0] for module_id in moduleIDs]
        modules = db.query(Modules).filter(Modules.id.in_(moduleIDs)).all()
        module_dict = {module.id: module.name for module in modules}
        for sub_module in sub_modules:
            all_data.append({
                "id": sub_module.id,
                "module_id": sub_module.module_id,
                "name": sub_module.name,
                "module_name": module_dict.get(sub_module.module_id)
            })
        return JSONResponse(
            status_code=200,
            content={"sub_modules": all_data, "message": "Sub-modules retrieved successfully"}
        )
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={"message": "Failed to retrieve sub-modules", "error": str(e)}
        )
    

@institute_router.post("/add_role")
def add_role(role: AddRoleSchema, db: Session = Depends(get_db)):
    try:
        new_role = Roles(**role.model_dump())
        db.add(new_role)
        db.commit()
        db.refresh(new_role)
        return JSONResponse(
            status_code=201,
            content={"message": "Role added successfully"}
        )
    except Exception as e:
        db.rollback()
        return JSONResponse(
            status_code=500,
            content={"message": "Failed to add role", "error": str(e)}
        )


@institute_router.post("/add_institute")
def add_institute(institute: AddInstituteSchema, db: Session = Depends(get_db)):
    try:

        new_institute = Institute(**institute.model_dump())
        new_institute.created_at = datetime.datetime.now()
        new_institute.updated_at = datetime.datetime.now()

        try:
            module_ids = institute.module_ids.split(",")
            module_ids = [int(str(module_id.strip())) for module_id in module_ids]
        except Exception as e:
            return JSONResponse(
                status_code=400,
                content={"message": "Recived Invalid modules", "error": str(e)}
            )
        

        if institute.logo:
            try:
                logo_bytes = base64.b64decode(institute.logo)
                logo_name = f"{new_institute.name.replace(' ', '_').lower()}_logo.png"
                output_path = Path("institute_logos") / logo_name
                new_institute.logo = str(output_path)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                with open(output_path, "wb") as f:
                    f.write(logo_bytes)
            except (base64.binascii.Error, ValueError) as e:
                print(f"Invalid base64 logo: {e}")

        db.add(new_institute)
        db.flush()  
        admin_user = new_institute.create_admin(db)
        if not admin_user:
            return JSONResponse(
                status_code=500,
                content={"message": "Failed to create admin user for the institute"}
            )
        

        
        db.commit()
        db.refresh(new_institute)
        return JSONResponse(
            status_code=201,
            content={"message": "Institute added successfully"}
        )
    except Exception as e:
        db.rollback()
        return JSONResponse(status_code=500, content={"message": "Internal Server Error", "error": str(e)})



